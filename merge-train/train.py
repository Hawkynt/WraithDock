"""The merge train: batches the eligible pull requests, runs the full battery once on the batch, and
merges it. Specification: CONTRIBUTING.md, "The merge train".

The domain (`Train`, `Pull`, the pure helpers) knows nothing of the GitHub API or of subprocesses; it
talks to a `github` and a `git` gateway. `GitHub` and `Git` below are the production gateways.
"""
import base64
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import NamedTuple

TRAIN_BRANCH = 'merge-train'
REFRESH_BRANCH = 'generated/refresh'
ACTIONS_BOT_ID = 41898282  # github-actions[bot]: the workflow token's own pull requests
STATUS_CONTEXT = 'train/full'
WORKFLOWS_DIR = '.github/workflows/'
HOLD_LABEL = 'train:hold'
REBASE_LABEL = 'needs-rebase'
MANUAL_LABEL = 'merge-manually'
LOST_DISPATCH_SECONDS = 10 * 60
PREFIX = re.compile(r'^[+*#!-]\s')
# Lines that would record an AI as co-author or generator. The house rule forbids them in history.
ATTRIBUTION = re.compile(
    r'^\s*(co-authored-by:.*\b(claude|anthropic|copilot|openai|chatgpt|gpt|gemini|codex)\b.*'
    r'|.*generated with \[?(claude|copilot|chatgpt|codex|gemini).*)$', re.IGNORECASE)


class MergeRefused(Exception):
    """GitHub declined to merge a pull request for a reason of the pull request's own — unsigned
    commits, a rule it breaks. Retrying the same head cannot help."""


class Repository(NamedTuple):
    id: int
    full_name: str
    owner_id: int
    default_branch: str


class Pull(NamedTuple):
    number: int
    title: str
    body: str
    author_id: int
    head_sha: str
    head_repo_id: int
    base_ref: str
    draft: bool
    labels: tuple
    head_ref: str = ''


class Car(NamedTuple):
    number: int
    head: str
    base: str
    commit: str


class Config(NamedTuple):
    gate_workflow: str
    full_workflow: str
    nightly_workflow: str
    max_batch: int
    can_write_workflows: bool
    dispatch_nightly: bool
    refresh_workflows: tuple = ()


# -- pure helpers ------------------------------------------------------------------------------

def is_merge_command(body):
    first = (body or '').strip().splitlines()[0:1]
    return bool(first) and re.fullmatch(r'/merge(\s.*)?', first[0].strip()) is not None


def commit_title(pull):
    title = pull.title.strip()
    if not PREFIX.match(title):
        title = f'* {title}'
    return f'{title} (#{pull.number})'


def commit_body(pull):
    kept = [line.rstrip() for line in (pull.body or '').replace('\r\n', '\n').split('\n')
            if not ATTRIBUTION.match(line)]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(kept)).strip()


def car_message(pull, base):
    return (f'{commit_title(pull)}\n\n'
            f'Merge-Train-Pull: {pull.number}\nMerge-Train-Head: {pull.head_sha}\nMerge-Train-Base: {base}\n')


def parse_car(message):
    fields = dict(re.findall(r'^Merge-Train-(Pull|Head|Base): (\S+)$', message, re.MULTILINE))
    return int(fields['Pull']), fields['Head'], fields['Base']


def first_half(cars):
    return cars[:math.ceil(len(cars) / 2)]


# -- the domain --------------------------------------------------------------------------------

class Train:
    def __init__(self, github, git, repository, config, now=time.time, log=print):
        self.github, self.git, self.repo, self.config = github, git, repository, config
        self.now, self.log = now, log

    def command(self, pull_number, comment_id, commenter_id, body):
        """`/merge` from the owner: approve the current head, its waiting fork runs, and requeue it."""
        if commenter_id != self.repo.owner_id or not is_merge_command(body):
            return
        pull = self.github.pull(pull_number)
        if pull is None:
            return
        self.github.approve_pending_runs(pull.head_sha)
        if self.github.latest_status(pull.head_sha) == 'failure':
            self.github.set_status(pull.head_sha, 'pending', 'requeued by /merge')
        self.github.react(comment_id, '+1')
        self.log(f'#{pull_number} approved at {pull.head_sha}')

    def tick(self):
        """Advance the train by one step, whatever woke it."""
        main = self.github.branch_sha(self.repo.default_branch)
        tip = self.github.branch_sha(TRAIN_BRANCH)
        if tip is not None:
            cars = self.git.cars(TRAIN_BRANCH)
            run = self.github.latest_run(self.config.full_workflow, TRAIN_BRANCH, tip)
            if not cars or cars[0].base != main:
                self.log('main moved under the train; reassembling')
                if run and run['status'] != 'completed':
                    self.github.cancel(run['id'])
                self.github.delete_branch(TRAIN_BRANCH)
            elif run is None:
                if self.now() - self.git.commit_time(tip) > LOST_DISPATCH_SECONDS:
                    self.log('no full run for the train; dispatching again')
                    self.github.dispatch(self.config.full_workflow, TRAIN_BRANCH)
                return
            elif run['status'] != 'completed':
                self.log(f'train of {len(cars)} running: {run["html_url"]}')
                return
            elif run['conclusion'] == 'success':
                self.land(cars, run)
            elif run['run_attempt'] < 2:
                self.log('full run failed; re-running the failed jobs once')
                self.github.rerun_failed(run['id'])
                return
            else:
                self.github.delete_branch(TRAIN_BRANCH)
                if len(cars) == 1:
                    self.reject(cars[0], run)
                else:
                    half = first_half(cars)
                    self.log(f'train of {len(cars)} failed; trying the first {len(half)} alone')
                    return self.assemble(only={car.number for car in half})
        self.assemble()

    def reject(self, car, run):
        self.github.set_status(car.head, 'failure', 'the full battery failed in the merge train',
                               run['html_url'])
        self.github.comment(car.number, f'The full battery failed on this pull request in the merge train: '
                                        f'{run["html_url"]}\n\nPush a fix, or comment `/merge` to retry.')
        self.log(f'#{car.number} rejected')

    def land(self, cars, run):
        landed, refreshes_only = None, True
        for car in cars:
            pull = self.github.pull(car.number)
            if pull is None or pull.head_sha != car.head:
                self.log(f'#{car.number} changed after boarding; it and the rest ride the next train')
                break
            self.github.set_status(car.head, 'success', 'the full battery passed in the merge train',
                                   run['html_url'])
            try:
                self.github.merge(car.number, car.head, commit_title(pull), commit_body(pull))
            except MergeRefused as refusal:
                self.github.set_status(car.head, 'failure', f'GitHub refused the merge: {refusal}')
                self.github.comment(car.number, f'The full battery passed, but GitHub refused to merge this '
                                                f'pull request: {refusal}\n\nPush a fix, or comment `/merge` '
                                                f'to retry.')
                self.log(f'#{car.number} refused: {refusal}; the rest ride the next train')
                break
            self.log(f'merged #{car.number}')
            landed = car
            refreshes_only = refreshes_only and pull.head_ref == REFRESH_BRANCH
        if landed is not None:
            main = self.github.branch_sha(self.repo.default_branch)
            if self.github.tree_of(main) != self.github.tree_of(landed.commit):
                self.log(f'::error::{self.repo.default_branch} at {main} differs from the tree the train tested')
                self.github.set_status(main, 'failure', 'differs from the tree the merge train tested')
                self.github.dispatch(self.config.full_workflow, self.repo.default_branch)
        self.github.delete_branch(TRAIN_BRANCH)
        if landed is None:
            return
        follow_ups = list(self.config.refresh_workflows) if not refreshes_only else []
        if self.config.dispatch_nightly and self.config.nightly_workflow:
            follow_ups.append(self.config.nightly_workflow)
        for workflow in follow_ups:
            try:
                self.github.dispatch(workflow, self.repo.default_branch)
            except Exception as error:  # a repo without that workflow is not a failed merge
                self.log(f'{workflow} not dispatched: {error}')

    def eligible(self, pull):
        if pull.draft or pull.base_ref != self.repo.default_branch or HOLD_LABEL in pull.labels:
            return False
        if self.github.latest_status(pull.head_sha) == 'failure':
            return False
        trusted = pull.author_id in (self.repo.owner_id, ACTIONS_BOT_ID)
        if not (trusted and pull.head_repo_id == self.repo.id):
            approvals = self.github.owner_merge_comments(pull.number)
            pushed = self.github.head_pushed_at(pull)
            if not approvals or not pushed or max(approvals) < pushed:
                return False
        if self.config.gate_workflow and not self.github.gate_ok(pull):
            return False
        if self.github.touches_workflows(pull.number) and not self.config.can_write_workflows:
            if MANUAL_LABEL not in pull.labels:
                self.github.add_label(pull.number, MANUAL_LABEL)
            return False
        if MANUAL_LABEL in pull.labels:
            self.github.remove_label(pull.number, MANUAL_LABEL)
        return True

    def assemble(self, only=None):
        main = self.github.branch_sha(self.repo.default_branch)
        pulls = sorted(self.github.open_pulls(self.repo.default_branch), key=lambda p: p.number)
        candidates = [p for p in pulls if (only is None or p.number in only) and self.eligible(p)]
        if not candidates:
            self.log('nothing to board')
            return
        self.git.fetch(self.repo.default_branch, [p.number for p in candidates])
        current, boarded = main, []
        for pull in candidates:
            if len(boarded) >= self.config.max_batch:
                break
            ref = Git.pull_ref(pull.number)
            tree = self.git.merge_tree(current, ref)
            if tree is None:
                if current == main or self.git.merge_tree(main, ref) is None:
                    if REBASE_LABEL not in pull.labels:
                        self.github.add_label(pull.number, REBASE_LABEL)
                    self.log(f'#{pull.number} conflicts with {self.repo.default_branch}')
                else:
                    self.log(f'#{pull.number} conflicts with the batch; next train')
                continue
            if REBASE_LABEL in pull.labels:
                self.github.remove_label(pull.number, REBASE_LABEL)
            if tree == self.git.tree(current):
                self.log(f'#{pull.number} changes nothing on top of the batch; skipped')
                continue
            current = self.git.commit_tree(tree, current, car_message(pull, main))
            boarded.append(pull)
        if not boarded:
            return
        self.git.push(current, TRAIN_BRANCH)
        for pull in boarded:
            self.github.set_status(pull.head_sha, 'pending',
                                   f'boarded the merge train with {len(boarded) - 1} other(s)')
        self.github.dispatch(self.config.full_workflow, TRAIN_BRANCH)
        self.log(f'train of {len(boarded)} assembled: ' + ' '.join(f'#{p.number}' for p in boarded))


# -- gateways ----------------------------------------------------------------------------------

WAKE_POLL_SECONDS = 30
WAKE_DEADLINE_SECONDS = 50 * 60


def caller_workflow(workflow_ref):
    # GITHUB_WORKFLOW_REF of a reusable workflow names its caller: owner/repo/.github/workflows/train.yml@ref
    name = workflow_ref.split('@', 1)[0].rsplit('/', 1)[-1]
    return name or 'train.yml'


def wake(github, workflows, caller, ref, sleep=time.sleep, now=time.monotonic, deadline=WAKE_DEADLINE_SECONDS):
    """CONTRIBUTING.md, "Waking": wait for the dispatched gate/full runs still in flight, then dispatch
    the caller's train. A run started with GITHUB_TOKEN fires no workflow_run event, and the schedule is
    best-effort. Returns whether the train was dispatched."""
    # A workflow ending in its own wake-train job wakes the train when done: waiting here would only
    # hold one of the account's few concurrent runners.
    pending = [run for workflow in dict.fromkeys(w for w in workflows if w)
               if not github.wakes_train(workflow)
               for run in github.dispatched_in_flight(workflow)]
    if not pending:
        return False
    start = now()
    while pending and now() - start < deadline:
        sleep(WAKE_POLL_SECONDS)
        pending = [run for run in pending if not github.run_done(run)]
    github.dispatch(caller, ref)
    return True


class Git:
    IDENTITY = {'GIT_AUTHOR_NAME': 'github-actions[bot]', 'GIT_COMMITTER_NAME': 'github-actions[bot]',
                'GIT_AUTHOR_EMAIL': '41898282+github-actions[bot]@users.noreply.github.com',
                'GIT_COMMITTER_EMAIL': '41898282+github-actions[bot]@users.noreply.github.com'}

    def __init__(self, work):
        self.work = work

    @staticmethod
    def pull_ref(number):
        return f'refs/remotes/pull/{number}'

    def run(self, *arguments, check=True):
        process = subprocess.run(['git', *arguments], cwd=self.work, capture_output=True, text=True,
                                 env=dict(os.environ, **self.IDENTITY))
        if check and process.returncode != 0:
            raise RuntimeError(f'git {" ".join(arguments)}: {process.stderr.strip()}')
        return process

    def fetch(self, branch, numbers=()):
        self.run('fetch', '--no-tags', '--quiet', 'origin', f'+refs/heads/{branch}:refs/remotes/origin/{branch}',
                 *[f'+refs/pull/{n}/head:{self.pull_ref(n)}' for n in numbers])

    def cars(self, branch):
        self.fetch(branch)
        tip = f'refs/remotes/origin/{branch}'
        try:
            _, _, base = parse_car(self.run('log', '-1', '--format=%B', tip).stdout)
        except KeyError:  # not a train the train assembled: treat it as stale
            return []
        log = self.run('log', '--reverse', '--format=%H%x1f%B%x1e', f'{base}..{tip}').stdout
        cars = []
        for entry in filter(str.strip, log.split('\x1e')):
            commit, message = entry.strip().split('\x1f', 1)
            number, head, car_base = parse_car(message)
            cars.append(Car(number, head, car_base, commit))
        return cars

    def merge_tree(self, ours, theirs):
        process = self.run('merge-tree', '--write-tree', '--no-messages', ours, theirs, check=False)
        if process.returncode == 1:
            return None
        if process.returncode != 0:
            raise RuntimeError(f'git merge-tree: {process.stderr.strip()}')
        return process.stdout.split()[0]

    def tree(self, commit):
        return self.run('rev-parse', f'{commit}^{{tree}}').stdout.strip()

    def commit_tree(self, tree, parent, message):
        return self.run('commit-tree', tree, '-p', parent, '-m', message).stdout.strip()

    def commit_time(self, commit):
        self.run('fetch', '--no-tags', '--quiet', 'origin', commit, check=False)
        return int(self.run('log', '-1', '--format=%ct', commit).stdout.strip())

    def push(self, commit, branch):
        self.run('push', '--force', '--quiet', 'origin', f'{commit}:refs/heads/{branch}')


class GitHub:
    def __init__(self, repository, gate_workflow):
        self.repo, self.gate = repository, gate_workflow
        self.base = f'repos/{repository.full_name}'

    def api(self, path, method='GET', body=None, paginate=False, allow=()):
        arguments = ['gh', 'api', '--method', method, path if path.startswith('repos/') else f'{self.base}/{path}']
        if paginate:
            arguments += ['--paginate', '--slurp']
        if body is not None:
            arguments += ['--input', '-']
        process = subprocess.run(arguments, input=json.dumps(body) if body is not None else None,
                                 capture_output=True, text=True)
        if process.returncode != 0:
            if any(f'HTTP {code}' in process.stderr for code in allow):
                return None
            raise RuntimeError(f'{method} {path}: {process.stderr.strip()}')
        return json.loads(process.stdout) if process.stdout.strip() else None

    def pages(self, path):
        return [item for page in self.api(path, paginate=True) for item in
                (page if isinstance(page, list) else page.get('workflow_runs', page.get('statuses', [])))]

    @staticmethod
    def to_pull(data):
        head = data['head']
        return Pull(number=data['number'], title=data['title'], body=data.get('body') or '',
                    author_id=data['user']['id'], head_sha=head['sha'],
                    head_repo_id=(head.get('repo') or {}).get('id'), base_ref=data['base']['ref'],
                    draft=data.get('draft', False), labels=tuple(l['name'] for l in data.get('labels', [])),
                    head_ref=head['ref'])

    def open_pulls(self, base):
        return [self.to_pull(p) for p in self.pages(f'pulls?state=open&base={base}&per_page=100')]

    def pull(self, number):
        data = self.api(f'pulls/{number}')
        return self.to_pull(data) if data['state'] == 'open' else None

    def gate_ok(self, pull):
        # The newest run of the gate workflow on exactly this head decides, whatever event made it. A
        # skipped run is no run: smoke.yml skips its job on the pull_request event of a branch of this
        # repo, because the push already ran it. Nor is a run waiting for approval: GitHub holds the
        # pull_request run of a head automation pushed (Generate's refresh commit) for one, while
        # Generate's own dispatch of the gate answers for that head. A fork's head with nothing but
        # such a run stays red until `/merge` approves it.
        runs = [r for r in self.api(f'actions/workflows/{self.gate}/runs?head_sha={pull.head_sha}&per_page=50')
                ['workflow_runs'] if r['conclusion'] not in ('skipped', 'action_required')]
        if not runs:
            return False
        latest = max(runs, key=lambda r: r['created_at'])
        return latest['status'] == 'completed' and latest['conclusion'] == 'success'

    def head_pushed_at(self, pull):
        # The newest run the pull_request event made for this head on this pull request's branch: a
        # push of the head (or a push back to it) creates one, so an older approval cannot cover it.
        runs = [r for r in self.api(f'actions/runs?head_sha={pull.head_sha}&event=pull_request&per_page=100')
                ['workflow_runs']
                if r['head_branch'] == pull.head_ref and (r.get('head_repository') or {}).get('id') == pull.head_repo_id]
        return max((r['created_at'] for r in runs), default=None)

    def owner_merge_comments(self, number):
        return [c['created_at'] for c in self.pages(f'issues/{number}/comments?per_page=100')
                if c['user']['id'] == self.repo.owner_id and is_merge_command(c['body'])]

    def touches_workflows(self, number):
        return any(f['filename'].startswith(WORKFLOWS_DIR) or (f.get('previous_filename') or '').startswith(WORKFLOWS_DIR)
                   for f in self.pages(f'pulls/{number}/files?per_page=100'))

    def add_label(self, number, name):
        self.api('labels', 'POST', {'name': name, 'color': 'ededed'}, allow=(422,))
        self.api(f'issues/{number}/labels', 'POST', {'labels': [name]})

    def remove_label(self, number, name):
        self.api(f'issues/{number}/labels/{name}', 'DELETE', allow=(404,))

    def comment(self, number, body):
        self.api(f'issues/{number}/comments', 'POST', {'body': body})

    def react(self, comment_id, content):
        self.api(f'issues/comments/{comment_id}/reactions', 'POST', {'content': content})

    def latest_status(self, sha):
        for status in self.api(f'commits/{sha}/statuses?per_page=100'):
            if status['context'] == STATUS_CONTEXT:
                return status['state']
        return None

    def set_status(self, sha, state, description, url=None):
        body = {'state': state, 'context': STATUS_CONTEXT, 'description': description[:140]}
        if url:
            body['target_url'] = url
        self.api(f'statuses/{sha}', 'POST', body)

    def branch_sha(self, name):
        data = self.api(f'git/ref/heads/{name}', allow=(404,))
        return data['object']['sha'] if data else None

    def delete_branch(self, name):
        self.api(f'git/refs/heads/{name}', 'DELETE', allow=(404, 422))

    def tree_of(self, sha):
        return self.api(f'git/commits/{sha}')['tree']['sha']

    def dispatch(self, workflow, ref):
        self.api(f'actions/workflows/{workflow}/dispatches', 'POST', {'ref': ref})

    def dispatched_in_flight(self, workflow):
        runs = self.api(f'actions/workflows/{workflow}/runs?event=workflow_dispatch&per_page=50',
                        allow=(404,)) or {'workflow_runs': []}
        return [r['id'] for r in runs['workflow_runs']
                if r.get('event') == 'workflow_dispatch' and r['status'] != 'completed']

    def wakes_train(self, workflow):
        data = self.api(f'contents/{WORKFLOWS_DIR}{workflow}?ref={self.repo.default_branch}', allow=(404,))
        if not data or 'content' not in data:
            return False
        text = base64.b64decode(data['content']).decode('utf-8', 'replace')
        return 'wake-train:' in text and 'workflow run train.yml' in text

    def run_done(self, run_id):
        return self.api(f'actions/runs/{run_id}')['status'] == 'completed'

    def latest_run(self, workflow, branch, sha):
        runs = [r for r in self.api(f'actions/workflows/{workflow}/runs?branch={branch}&head_sha={sha}&per_page=20')
                ['workflow_runs'] if r['head_sha'] == sha]
        return max(runs, key=lambda r: r['created_at']) if runs else None

    def rerun_failed(self, run_id):
        self.api(f'actions/runs/{run_id}/rerun-failed-jobs', 'POST', allow=(403,))

    def cancel(self, run_id):
        self.api(f'actions/runs/{run_id}/cancel', 'POST', allow=(409,))

    def approve_pending_runs(self, sha):
        for run in self.api(f'actions/runs?head_sha={sha}&status=action_required&per_page=100')['workflow_runs']:
            self.api(f'actions/runs/{run["id"]}/approve', 'POST', allow=(403, 404, 422))

    def merge(self, number, sha, title, body):
        # Right after the previous merge GitHub may still be recomputing mergeability: 405/409 then
        # mean "try again", not "refused".
        for attempt in range(6):
            try:
                result = self.api(f'pulls/{number}/merge', 'PUT',
                                  {'sha': sha, 'merge_method': 'squash', 'commit_title': title,
                                   'commit_message': body}, allow=(405, 409) if attempt < 5 else ())
            except RuntimeError as error:
                if re.search(r'HTTP 4\d\d', str(error)):
                    raise MergeRefused(str(error).split('HTTP', 1)[-1].strip()) from error
                raise
            if result is not None:
                if not result.get('merged'):
                    raise MergeRefused(result.get('message', 'not merged'))
                return result['sha']
            time.sleep(5)


def main(mode):
    full_name = os.environ['GITHUB_REPOSITORY']
    data = json.loads(subprocess.check_output(['gh', 'api', f'repos/{full_name}'], text=True))
    repository = Repository(id=data['id'], full_name=full_name, owner_id=data['owner']['id'],
                            default_branch=data['default_branch'])
    app = os.environ.get('CAN_WRITE_WORKFLOWS') == 'true'
    config = Config(gate_workflow=os.environ.get('GATE_WORKFLOW', 'smoke.yml'),
                    full_workflow=os.environ.get('FULL_WORKFLOW', 'ci.yml'),
                    nightly_workflow=os.environ.get('NIGHTLY_WORKFLOW', 'nightly.yml'),
                    max_batch=int(os.environ.get('MAX_BATCH', '8')),
                    can_write_workflows=app, dispatch_nightly=not app,
                    refresh_workflows=tuple(os.environ.get('REFRESH_WORKFLOWS', 'generate.yml').split()))
    train = Train(GitHub(repository, config.gate_workflow), Git(os.environ.get('GITHUB_WORKSPACE', '.')),
                  repository, config)
    if mode == 'wake':
        github = GitHub(repository, config.gate_workflow)
        caller = caller_workflow(os.environ.get('GITHUB_WORKFLOW_REF', ''))
        if wake(github, (config.gate_workflow, config.full_workflow), caller, repository.default_branch):
            print(f'woke {caller}')
        else:
            print('no dispatched run in flight; nothing to wake')
        return
    if mode == 'command':
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
        train.command(pull_number=event['issue']['number'], comment_id=event['comment']['id'],
                      commenter_id=event['comment']['user']['id'], body=event['comment']['body'])
    else:
        train.tick()


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else 'tick')
