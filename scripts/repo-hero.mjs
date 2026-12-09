#!/usr/bin/env node
// repo-hero — renders the README hero card of a repository without a UI: docs/hero.svg.
//
// Every repository shows one image under its pitch (repo-readme/README.md). A GUI repo shows its main
// window; any other repo, unless it has a better hook, shows this card. It is rendered from the README
// itself — the title, the pitch, the first features — so it can never disagree with the text, and
// it is regenerated on every push and after every merge (generate.yml + commit-generated-file).
//
// Output is deterministic: the same README and language give byte-identical SVG, so an unchanged
// README commits nothing.
//
//   node repo-hero.mjs [--root .] [--out docs/hero.svg] [--language C#] [--repo Owner/Name]
//   node repo-hero.mjs --self-test [--verbose]
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const WIDTH = 1200;
export const HEIGHT = 400;
const PAD = 64;

// GitHub linguist colours for the languages these repositories are written in.
export const LANGUAGE_COLORS = {
  'C#': '#178600', 'C++': '#f34b7d', 'C': '#555555', 'JavaScript': '#f1e05a', 'TypeScript': '#3178c6',
  'Python': '#3572A5', 'Go': '#00ADD8', 'Perl': '#0298c3', 'PHP': '#4F5D95', 'Assembly': '#6E4C13',
  'Batchfile': '#C1F12E', 'MQL5': '#4A76B8', 'MQL4': '#62A8D6', 'QuickBASIC': '#008080',
  'PowerBASIC': '#8a0707', 'Rust': '#dea584', 'Java': '#b07219', 'HTML': '#e34c26', 'CSS': '#663399',
  'Shell': '#89e051', 'PowerShell': '#012456', 'Visual Basic .NET': '#945db7',
};
const FALLBACK_COLOR = '#8957D5';

const EXTENSIONS = {
  '.cs': 'C#', '.cpp': 'C++', '.cc': 'C++', '.cxx': 'C++', '.hpp': 'C++', '.c': 'C', '.h': 'C',
  '.js': 'JavaScript', '.mjs': 'JavaScript', '.ts': 'TypeScript', '.py': 'Python', '.go': 'Go',
  '.pl': 'Perl', '.pm': 'Perl', '.php': 'PHP', '.asm': 'Assembly', '.bat': 'Batchfile',
  '.cmd': 'Batchfile', '.mq5': 'MQL5', '.mqh': 'MQL5', '.mq4': 'MQL4', '.bas': 'QuickBASIC',
  '.rs': 'Rust', '.java': 'Java', '.html': 'HTML', '.ps1': 'PowerShell', '.sh': 'Shell', '.vb': 'Visual Basic .NET',
};

// --- Reading the README ------------------------------------------------------------------------

export function stripMarkdown(text) {
  return text
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/<[^>]+>/g, '')
    .replace(/(\*\*|__)(.+?)\1/g, '$2')
    .replace(/(^|[\s(])[*_]([^*_\s][^*_]*?)[*_](?=[\s).,;:!?]|$)/g, '$1$2')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/\s+/g, ' ')
    .trim();
}

export function readReadme(markdown) {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const inFence = [];
  let fence = false;
  for (const line of lines) { if (/^\s*(```|~~~)/.test(line)) fence = !fence; inFence.push(fence); }

  const titleIndex = lines.findIndex((l, i) => !inFence[i] && /^#\s+\S/.test(l));
  const title = titleIndex >= 0 ? stripMarkdown(lines[titleIndex].replace(/^#\s+/, '')) : '';

  // The pitch: the first blockquote; failing that, the first plain paragraph that is not badges.
  let pitch = '';
  const quote = lines.findIndex((l, i) => !inFence[i] && i > titleIndex && /^\s*>/.test(l));
  const firstSection = lines.findIndex((l, i) => !inFence[i] && /^##\s/.test(l));
  if (quote >= 0 && (firstSection < 0 || quote < firstSection)) {
    const quoted = [];
    for (let i = quote; i < lines.length && /^\s*>/.test(lines[i]); ++i) {
      const text = lines[i].replace(/^\s*>\s?/, '');
      if (text.trim() === '' && quoted.length) break;
      quoted.push(text);
    }
    pitch = stripMarkdown(quoted.join(' '));
  } else {
    for (let i = titleIndex + 1; i < lines.length; ++i) {
      if (inFence[i] || /^#/.test(lines[i])) { if (/^##\s/.test(lines[i])) break; continue; }
      const paragraph = [];
      while (i < lines.length && lines[i].trim() !== '' && !/^#/.test(lines[i])) paragraph.push(lines[i++]);
      const text = stripMarkdown(paragraph.join(' '));
      if (text.length > 20 && !/^[\[!<]/.test(paragraph[0] ?? '')) { pitch = text; break; }
    }
  }

  // Features: the bullets of the first section whose title says so, each cut to its label.
  const features = [];
  const featureHeading = lines.findIndex((l, i) => !inFence[i] && /^##\s.*\b(Features|Highlights)\b/i.test(l));
  if (featureHeading >= 0) {
    for (let i = featureHeading + 1; i < lines.length && !/^##\s/.test(lines[i]); ++i) {
      if (inFence[i]) continue;
      const bullet = lines[i].match(/^[-*]\s+(.*)$/);
      if (bullet) features.push(featureLabel(bullet[1]));
      if (features.length === 6) break;
    }
  }
  return { title, pitch, features: features.filter(Boolean) };
}

export function featureLabel(bullet) {
  // The bold lead-in is the author's own label when there is one.
  const bold = bullet.match(/^\*\*(.+?)\*\*/);
  let label = stripMarkdown(bold ? bold[1] : bullet);
  label = label.split(/\s+[—–-]\s+|:\s|\.\s|,\s|\s\(/)[0].replace(/[.:;,]$/, '').trim();
  return shorten(label, 24);
}

// A chip is a label, not a sentence cut short: whole words that fit, no dangling connective, no
// ellipsis. Only a single word longer than the chip is truncated.
const CONNECTIVES = /\s+(and|or|to|from|with|for|of|the|a|an|in|on|by|into|via)$/i;
export function shorten(label, max) {
  if (label.length <= max) return label;
  const words = label.split(' ');
  let out = '';
  for (const word of words) {
    const next = out ? `${out} ${word}` : word;
    if (next.length > max) break;
    out = next;
  }
  while (CONNECTIVES.test(out)) out = out.replace(CONNECTIVES, '');
  return out || truncate(label, max);
}

export function truncate(text, max) {
  if (text.length <= max) return text;
  const cut = text.slice(0, max - 1);
  const space = cut.lastIndexOf(' ');
  return (space > max * 0.6 ? cut.slice(0, space) : cut).replace(/[\s,;:.]+$/, '') + '…';
}

// --- Language ----------------------------------------------------------------------------------

export function detectLanguage(files) {
  const counts = new Map();
  for (const file of files) {
    if (/(^|\/)(node_modules|vendor|third[-_]party|fixtures|packages)\//i.test(file)) continue;
    const language = EXTENSIONS[path.extname(file).toLowerCase()];
    if (language) counts.set(language, (counts.get(language) ?? 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0]?.[0] ?? '';
}

// --- Layout ------------------------------------------------------------------------------------

// No font metrics without a browser: an average advance per character, deliberately generous so
// that a line never overflows in any of the sans-serif faces GitHub falls back through.
export const advance = (text, size) => [...text].length * size * 0.56;

export function wrap(text, size, width, maxLines) {
  const words = text.split(' ').filter(Boolean);
  const lines = [];
  let line = '';
  for (const word of words) {
    const next = line ? `${line} ${word}` : word;
    if (advance(next, size) <= width) { line = next; continue; }
    if (line) lines.push(line);
    line = word;
    if (lines.length === maxLines) break;
  }
  if (lines.length < maxLines && line) lines.push(line);
  if (lines.length === maxLines && lines.join(' ').length < words.join(' ').length) {
    let last = lines[maxLines - 1];
    while (last && advance(`${last}…`, size) > width) last = last.replace(/\s*\S+$/, '');
    lines[maxLines - 1] = `${last.replace(/[\s,;:.—–-]+$/, '')}…`;
  }
  return lines;
}

const escapeXml = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

export function render({ title, pitch, features, language }) {
  const color = LANGUAGE_COLORS[language] ?? FALLBACK_COLOR;
  const inner = WIDTH - 2 * PAD;
  const titleSize = advance(title, 64) <= inner - 220 ? 64 : 48;
  const titleText = truncate(title, Math.floor((inner - 220) / (titleSize * 0.56)));
  const pitchLines = wrap(pitch, 26, inner, 3);

  const chips = [];
  let x = PAD;
  for (const feature of features) {
    const w = Math.ceil(advance(feature, 20) * 0.92 + 40);
    if (x + w > WIDTH - PAD) break;
    chips.push({ x, w, text: feature });
    x += w + 14;
  }

  const out = [];
  out.push(`<svg xmlns="http://www.w3.org/2000/svg" width="${WIDTH}" height="${HEIGHT}" viewBox="0 0 ${WIDTH} ${HEIGHT}" role="img" aria-label="${escapeXml(`${title}: ${pitch}`)}">`);
  out.push(`<title>${escapeXml(title)}</title>`);
  out.push('<style>');
  out.push('  .bg{fill:#ffffff}.edge{stroke:#d0d7de}.title{fill:#1f2328}.pitch{fill:#59636e}.chip{fill:#f6f8fa;stroke:#d0d7de}.chiptext{fill:#1f2328}.lang{fill:#59636e}');
  out.push('  @media (prefers-color-scheme: dark){.bg{fill:#0d1117}.edge{stroke:#30363d}.title{fill:#f0f6fc}.pitch{fill:#9198a1}.chip{fill:#151b23;stroke:#3d444d}.chiptext{fill:#f0f6fc}.lang{fill:#9198a1}}');
  out.push('  text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans",Helvetica,Arial,sans-serif}');
  out.push('</style>');
  out.push(`<clipPath id="card"><rect x="0" y="0" width="${WIDTH}" height="${HEIGHT}" rx="16"/></clipPath>`);
  out.push(`<rect class="bg edge" x="0.5" y="0.5" width="${WIDTH - 1}" height="${HEIGHT - 1}" rx="16" stroke-width="1"/>`);
  out.push(`<rect x="0" y="0" width="${WIDTH}" height="8" fill="${color}" clip-path="url(#card)"/>`);
  if (language) {
    const lx = WIDTH - PAD - advance(language, 22);
    out.push(`<circle cx="${Math.round(lx - 18)}" cy="${PAD + 14}" r="8" fill="${color}"/>`);
    out.push(`<text class="lang" x="${Math.round(lx)}" y="${PAD + 22}" font-size="22">${escapeXml(language)}</text>`);
  }
  out.push(`<text class="title" x="${PAD}" y="${PAD + 48}" font-size="${titleSize}" font-weight="700">${escapeXml(titleText)}</text>`);
  pitchLines.forEach((line, i) =>
    out.push(`<text class="pitch" x="${PAD}" y="${PAD + 112 + i * 38}" font-size="26">${escapeXml(line)}</text>`));
  for (const chip of chips) {
    out.push(`<rect class="chip" x="${chip.x}" y="${HEIGHT - PAD - 44}" width="${chip.w}" height="44" rx="22" stroke-width="1"/>`);
    out.push(`<text class="chiptext" x="${chip.x + chip.w / 2}" y="${HEIGHT - PAD - 15}" font-size="20" text-anchor="middle">${escapeXml(chip.text)}</text>`);
  }
  out.push('</svg>');
  return out.join('\n') + '\n';
}

// --- Command line ------------------------------------------------------------------------------

function gitFiles(root) {
  try {
    return execFileSync('git', ['ls-files'], { cwd: root, encoding: 'utf8' }).split('\n').filter(Boolean);
  } catch { return []; }
}

export function generate(root, { language = '', repo = '' } = {}) {
  const readme = readReadme(fs.readFileSync(path.join(root, 'README.md'), 'utf8'));
  const name = readme.title || repo.split('/').pop() || path.basename(path.resolve(root));
  return render({ ...readme, title: name, language: language || detectLanguage(gitFiles(root)) });
}

function run(argv) {
  const options = { root: '.', out: 'docs/hero.svg', language: '', repo: '' };
  for (let i = 0; i < argv.length; ++i) {
    switch (argv[i]) {
      case '--root': options.root = argv[++i]; break;
      case '--out': options.out = argv[++i]; break;
      case '--language': options.language = argv[++i] ?? ''; break;
      case '--repo': options.repo = argv[++i] ?? ''; break;
      case '--self-test': return selfTest(argv.includes('--verbose'));
      case '--verbose': break;
      default: console.error(`unknown argument ${argv[i]}`); return 2;
    }
  }
  const svg = generate(options.root, options);
  const out = path.resolve(options.root, options.out);
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, svg);
  console.log(`wrote ${path.relative(process.cwd(), out) || out}`);
  return 0;
}

// --- Self-test ---------------------------------------------------------------------------------

const FIXTURES = path.join(path.dirname(fileURLToPath(import.meta.url)), 'fixtures', 'repo-hero');

function selfTest(verbose) {
  let passed = 0, failed = 0;
  const ok = (name, condition) => { if (condition) { ++passed; return; } ++failed; console.log(`  FAIL ${name}`); };
  console.log('repo-hero self-test\n');

  ok('stripMarkdown unwraps links, bold and code', stripMarkdown('A [link](x) with **bold** and `code`') === 'A link with bold and code');
  ok('stripMarkdown drops images', stripMarkdown('![x](y.png) text') === 'text');
  ok('featureLabel takes the bold lead-in', featureLabel('**Reusable CI** — the whole gate') === 'Reusable CI');
  ok('featureLabel cuts at a dash', featureLabel('Collections — lists and maps') === 'Collections');
  ok('featureLabel shortens at a word and drops a dangling connective',
    featureLabel('Dated releases and nightlies') === 'Dated releases' &&
    featureLabel('Trusted Publishing to nuget.org') === 'Trusted Publishing');
  ok('featureLabel cuts at a comma', featureLabel('Versions from files, never tags') === 'Versions from files');
  ok('detectLanguage counts sources, not fixtures',
    detectLanguage(['a.cs', 'b.cs', 'fixtures/x.php', 'fixtures/y.php', 'fixtures/z.php', 'c.php']) === 'C#');
  ok('detectLanguage breaks a tie by name', detectLanguage(['a.go', 'b.pl']) === 'Go');
  ok('wrap keeps every line inside the width', wrap('word '.repeat(80), 26, 600, 3).every(l => advance(l, 26) <= 600));
  ok('wrap ends a cut text with an ellipsis', wrap('word '.repeat(80), 26, 600, 3).at(-1).endsWith('…'));
  ok('wrap leaves a short text alone', wrap('short pitch', 26, 600, 3).join('|') === 'short pitch');
  ok('render escapes markup', render({ title: 'A<B', pitch: 'x & y', features: [], language: '' }).includes('A&lt;B'));
  ok('render is deterministic', render({ title: 'T', pitch: 'p', features: ['a'], language: 'Go' }) ===
    render({ title: 'T', pitch: 'p', features: ['a'], language: 'Go' }));

  const blockquote = readReadme('# Name\n\n[![CI](x/badge.svg)](y)\n\n> The pitch, **bold**.\n\n## ✨ Features\n\n- **One** — a\n- Two: b\n');
  ok('readReadme reads title, blockquote pitch and features',
    blockquote.title === 'Name' && blockquote.pitch === 'The pitch, bold.' && blockquote.features.join() === 'One,Two');
  const plain = readReadme('# Name\n\n![badge](https://img.shields.io/x)\n\nA plain first paragraph that pitches it.\n\n## Usage\n');
  ok('readReadme falls back to the first plain paragraph', plain.pitch === 'A plain first paragraph that pitches it.');

  const actual = generate(path.join(FIXTURES, 'root'), { language: 'PHP' });
  const golden = path.join(FIXTURES, 'hero.svg');
  if (!fs.existsSync(golden)) {
    fs.writeFileSync(golden, actual);
    console.log(`  WROTE golden file ${golden} — review it, then re-run.`);
  } else {
    const expected = fs.readFileSync(golden, 'utf8');
    ok('the fixture renders as the golden card', expected === actual);
    if (expected !== actual && verbose) { console.log('--- expected ---\n' + expected + '--- actual ---\n' + actual); }
  }

  console.log(`\n${passed} passed, ${failed} failed.`);
  return failed > 0 ? 1 : 0;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href)
  process.exit(run(process.argv.slice(2)));
