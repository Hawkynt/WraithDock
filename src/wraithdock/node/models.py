"""Local models for opencode on the node (PRD-08 PROF-29).

`wraithdock-node models` picks a model from the catalog that fits this PC, downloads it (resumable,
on first use, never on the stick), runs it in llama.cpp's `llama-server` as a user service on
127.0.0.1 and points opencode at it. The context is 256k, 512k or 1M tokens: past a model's
trained window llama.cpp stretches it with YaRN. `tune` benches batch sizes, and for MoE models
how many layers' experts stay on the CPU, and keeps the setting with the fastest coding turn.

Carried over from ClaudeLocal's launcher (catalog.mjs, hardware.mjs, backends.mjs, tune.mjs): the
catalog and its measured engine flags, the fit rules, the GGUF reader and the tuning search.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any

CONTEXTS = {"256k": 262144, "512k": 524288, "1m": 1048576}
HOST, PORT = "127.0.0.1", 8081
MIN_VRAM_MIB = 6 * 1024  # below this it is an integrated GPU or too small to help
TURN_PROMPT, TURN_OUTPUT = 8000, 500  # a typical coding-agent turn, for tuning
STATE = Path(".local/share/wraithdock/models")  # under the user's home
UNIT = "wraithdock-llm.service"

Run = Callable[[list[str]], int]


def _run(argv: list[str]) -> int:
    return subprocess.run(argv, check=False).returncode


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    origin: str
    repo: str
    files: tuple[str, ...]
    size_gb: float
    alias: str
    native: int
    family: str
    kv_kb: float
    dir: str = ""
    mmproj: str = ""
    links: Mapping[str, str] = field(default_factory=dict)
    ram_size_gb: float = 0.0
    runtime: str = "vulkan"
    vram_need_gb: float = 0.0
    slots: int = 0
    cache_k: str = ""
    cache_v: str = ""
    gpu_only: bool = False
    batch: int = 0
    ubatch: int = 0
    extra: tuple[str, ...] = ()

    def path(self, store: Path) -> Path:
        """The first file: llama-server finds further shards beside it."""
        return store / self.dir / Path(self.files[0]).name


def _data() -> dict[str, Any]:
    return tomllib.loads((files("wraithdock.node") / "models.toml").read_text(encoding="utf-8"))


def catalog() -> list[Model]:
    out = []
    for entry in _data()["models"]:
        entry = {k: tuple(v) if isinstance(v, list) else v for k, v in entry.items()}
        out.append(Model(**entry))
    return out


def find(model_id: str) -> Model:
    for m in catalog():
        if m.id == model_id:
            return m
    raise ValueError(f"no model {model_id!r}; `wraithdock-node models list` shows them")


def runtimes() -> dict[str, tuple[str, ...]]:
    return {k: tuple(v) for k, v in _data()["runtimes"].items()}


def context(text: str) -> int:
    if text.lower() not in CONTEXTS:
        raise ValueError(f"context {text!r}: choose 256k, 512k or 1m")
    return CONTEXTS[text.lower()]


# -- this PC --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Gpu:
    vendor: str
    name: str
    vram_mib: int


@dataclass(frozen=True)
class Hardware:
    ram_gb: float
    threads: int
    cores: int  # physical: llama.cpp gains nothing from SMT siblings
    gpus: tuple[Gpu, ...] = ()

    @property
    def gpu(self) -> Gpu | None:
        return max(self.gpus, key=lambda g: g.vram_mib) if self.gpus else None

    @property
    def vendor(self) -> str:
        return self.gpu.vendor if self.gpu else "none"


def parse_nvidia_smi(text: str) -> list[Gpu]:
    """nvidia-smi's CSV: --query-gpu=index,name,memory.total,driver_version, no header/units."""
    out = []
    for line in text.splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) >= 4 and f[0].isdigit():
            out.append(Gpu("nvidia", f[1], int(f[2]) if f[2].isdigit() else 0))
    return out


def parse_cuda_devices(text: str) -> list[Gpu]:
    """`llama-server --list-devices` from a CUDA build: "  CUDA0: <name> (16035 MiB, ...)"."""
    found = re.finditer(r"^\s*CUDA\d+: (.+?) \((\d+) MiB", text, re.MULTILINE)
    return [Gpu("nvidia", m.group(1), int(m.group(2))) for m in found]


def _nvidia_via_cuda(root: Path) -> list[Gpu]:
    """NVIDIA cards when nvidia-smi fails (NVML out of step with the driver) but CUDA works."""
    for name in ("cuda", "prism"):
        server = root / f"llama-{name}" / "llama-server"
        if not server.exists():
            continue
        env = {**os.environ, "LD_LIBRARY_PATH": str(server.parent)}
        try:
            done = subprocess.run([str(server), "--list-devices"], capture_output=True, text=True,
                                  env=env, check=False, timeout=30)  # fmt: skip
        except (OSError, subprocess.TimeoutExpired):
            continue
        if gpus := parse_cuda_devices(done.stdout + done.stderr):
            return gpus
    return []


def parse_amd_sysfs(entries: Sequence[Mapping[str, str]]) -> list[Gpu]:
    """Entries read from /sys/class/drm/card*/device: AMD cards with enough VRAM to help."""
    out = []
    for e in entries:
        if e.get("vendor", "").strip().lower() != "0x1002":
            continue
        vram = int(e.get("vram") or 0) // (1024 * 1024)
        if vram >= MIN_VRAM_MIB:
            out.append(
                Gpu("amd", (e.get("name") or f"AMD GPU {e.get('device', '')}").strip(), vram)
            )
    return out


def _amd_entries(root: Path = Path("/sys/class/drm")) -> list[dict[str, str]]:
    out = []
    for card in sorted(root.glob("card[0-9]*")):
        dev = card / "device"

        def read(name: str, dev: Path = dev) -> str:
            try:
                return (dev / name).read_text().strip()
            except OSError:
                return ""

        if "-" not in card.name:
            out.append(
                {
                    "vendor": read("vendor"),
                    "device": read("device"),
                    "vram": read("mem_info_vram_total"),
                    "name": read("product_name"),
                }
            )
    return out


def _physical_cores() -> int:
    seen = set()
    for cpu in Path("/sys/devices/system/cpu").glob("cpu[0-9]*/topology"):
        try:
            seen.add(((cpu / "physical_package_id").read_text(), (cpu / "core_id").read_text()))
        except OSError:
            continue
    return len(seen) or max(1, (os.cpu_count() or 2) // 2)


def detect(root: Path | None = None) -> Hardware:  # pragma: no cover - reads this machine
    try:
        smi = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        smi = ""
    nvidia = parse_nvidia_smi(smi) or _nvidia_via_cuda(root or Path.home() / STATE)
    ram = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    return Hardware(
        ram_gb=ram,
        threads=os.cpu_count() or 1,
        cores=_physical_cores(),
        gpus=tuple(nvidia + parse_amd_sysfs(_amd_entries())),
    )


# -- fit ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Fit:
    ok: bool
    tight: bool = False
    why: str = ""


def ram_need_gb(m: Model, ctx: int) -> int:
    """Weights plus the KV cache for `ctx` tokens, with room for the system. (ClaudeLocal divided
    the cache by a further 1024, which made it vanish; here it counts.)"""
    cache_gb = m.kv_kb * 1024 * ctx / 2**30
    return math.ceil((m.ram_size_gb or m.size_gb) * 1.1 + 4 + cache_gb)


def fit(m: Model, hw: Hardware, ctx: int) -> Fit:
    """Can this PC run it at this context, and why not."""
    vram_gb = hw.gpu.vram_mib / 1024 if hw.gpu else 0.0
    if m.vram_need_gb and vram_gb < m.vram_need_gb:
        return Fit(False, why=f"needs {m.vram_need_gb:g}+ GB VRAM")
    need = ram_need_gb(m, ctx)
    if hw.ram_gb + vram_gb < need:
        return Fit(False, why=f"needs ~{need} GB RAM")
    if hw.ram_gb < need or not hw.gpu:
        return Fit(True, True, f"tight: ~{need} GB RAM wanted" if hw.ram_gb < need else "no GPU")
    return Fit(True)


def runtime_for(m: Model, vendor: str) -> str:
    """The llama.cpp build a model runs on: the CUDA builds need NVIDIA, else their Vulkan twin."""
    if vendor != "nvidia":
        return {"prism": "prism-vulkan", "cuda": "vulkan"}.get(m.runtime, m.runtime)
    return m.runtime


def yarn(m: Model, ctx: int) -> int:
    """How far past its trained window the context stretches (1: not at all)."""
    return max(1, math.ceil(ctx / m.native))


SAMPLING = {  # each model card's recommended sampling
    "qwen38": ["--temp", "1.0", "--top-p", "0.95", "--top-k", "20", "--min-p", "0.0"],
    "qwen4": ["--temp", "1.0", "--top-p", "0.95", "--top-k", "20", "--min-p", "0.0"],
    "flint": ["--temp", "1.0", "--top-p", "0.95", "--top-k", "20", "--min-p", "0.0"],
    "glm": ["--temp", "1.0", "--top-p", "1.0", "--min-p", "0.0"],
    "deepseek41": ["--temp", "1.0", "--top-p", "1.0", "--min-p", "0.0"],
    "deepseek4": ["--temp", "1.0", "--top-p", "0.95", "--min-p", "0.0"],
    "qwen3next": [
        "--temp",
        "0.7",
        "--top-p",
        "0.8",
        "--top-k",
        "20",
        "--min-p",
        "0.0",
        "--repeat-penalty",
        "1.05",
    ],  # fmt: skip
    "qwen3moe": [
        "--temp",
        "0.7",
        "--top-p",
        "0.8",
        "--top-k",
        "20",
        "--min-p",
        "0.0",
        "--repeat-penalty",
        "1.05",
    ],  # fmt: skip
}


def server_args(
    m: Model, ctx: int, hw: Hardware, tuned: Mapping[str, Mapping[str, int]], store: Path
) -> list[str]:
    """llama-server's command line: the model's own flags, the tuned batch and CPU-expert split,
    threads on the physical cores, pinned (--cpu-strict) and at raised priority."""
    t = tuned.get(m.id, {})
    slots = m.slots or 2
    a = [
        "--model", str(m.path(store)), "--alias", m.alias, "--host", HOST, "--port", str(PORT),
        "--ctx-size", str(ctx),
        "--cache-type-k", m.cache_k or "q8_0", "--cache-type-v", m.cache_v or "q8_0",
        "--flash-attn", "on", "--threads", str(hw.cores), "--threads-batch", str(hw.cores),
        "--cpu-strict", "1", "--prio", "2",
        "--batch-size", str(t.get("batch") or m.batch or 4096),
        "--ubatch-size", str(t.get("ubatch") or m.ubatch or 4096),
        "--parallel", str(slots), "--kv-unified", "--cont-batching", "--cache-reuse", "256",
        "--no-context-shift", "--jinja", "--metrics",
    ]  # fmt: skip
    if m.gpu_only:
        a += ["--gpu-layers", "all"]
    else:
        a += ["--fit", "on", "--fit-target", str(1024 + 256 * slots)]
    a += list(m.extra)
    if "ncmoe" in t:
        a += ["--n-cpu-moe", str(t["ncmoe"])]
    if m.mmproj:
        a += ["--mmproj", str(store / m.dir / f"{m.family}-{m.mmproj}")]
    if (y := yarn(m, ctx)) > 1:
        a += ["--rope-scaling", "yarn", "--rope-scale", str(y), "--yarn-orig-ctx", str(m.native)]
    return a + SAMPLING.get(m.family, [])


# -- tuning ---------------------------------------------------------------------------------------


def gguf_block_count(path: Path) -> int | None:
    """The model's layer count from its GGUF header (`<arch>.block_count`)."""
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    with path.open("rb") as f:

        def u32() -> int:
            value: int = struct.unpack("<I", f.read(4))[0]
            return value

        def u64() -> int:
            value: int = struct.unpack("<Q", f.read(8))[0]
            return value

        def skip(kind: int) -> None:
            if kind == 8:  # string
                f.seek(u64(), 1)
            elif kind == 9:  # array
                inner, n = u32(), u64()
                if inner in sizes:
                    f.seek(sizes[inner] * n, 1)
                else:
                    for _ in range(n):
                        skip(inner)
            else:
                f.seek(sizes[kind], 1)

        if f.read(4) != b"GGUF":
            return None
        u32()
        u64()
        for _ in range(u64()):
            key = f.read(u64()).decode("utf-8", "replace")
            kind = u32()
            if key.endswith(".block_count") and kind in (4, 5):
                return u32()
            skip(kind)
    return None


def turn_seconds(prefill: float, decode: float) -> float:
    return TURN_PROMPT / prefill + TURN_OUTPUT / decode


Bench = Callable[[int, int], "tuple[float, float] | None"]  # (ubatch, ncmoe) -> (pp, tg) tok/s


def tune(m: Model, hw: Hardware, blocks: int, bench: Bench) -> dict[str, int]:
    """Every batch size, and for MoE models a spread of CPU-expert layer counts around the
    share that does not fit beside the cache; the fastest typical turn wins."""
    moe = m.family in ("qwen3next", "qwen3moe")
    ncmoes = [0]
    if moe:
        vram = (hw.gpu.vram_mib / 1024 if hw.gpu else 0) - 1.5
        est = round(blocks * min(1.0, max(0.0, 1 - vram / m.size_gb)))
        ncmoes = sorted({min(blocks, max(0, est + d)) for d in (-6, -3, 0, 3, 6)})
    best: tuple[float, int, int] | None = None
    for ub in (1024, 2048, 4096):
        for nc in ncmoes:
            r = bench(ub, nc)
            if r is None:
                continue
            turn = turn_seconds(*r)
            if best is None or turn < best[0]:
                best = (turn, ub, nc)
    if best is None:
        raise RuntimeError("no setting fit; choose a smaller context or model")
    return {"ubatch": best[1], "batch": best[1], **({"ncmoe": best[2]} if moe else {})}


def llama_bench(
    exe: Path, m: Model, store: Path, hw: Hardware
) -> Bench:  # pragma: no cover - needs the model and a GPU
    def bench(ub: int, nc: int) -> tuple[float, float] | None:
        argv = [str(exe), "-m", str(m.path(store)), "-p", "8192", "-n", "128", "-r", "1",
                "-fa", "on", "-t", str(hw.cores), "-b", str(ub), "-ub", str(ub),
                "-ncmoe", str(nc), "-o", "json"]  # fmt: skip
        env = {**os.environ, "LD_LIBRARY_PATH": str(exe.parent)}
        done = subprocess.run(argv, capture_output=True, text=True, env=env, check=False)
        try:
            rows = json.loads(done.stdout)
        except ValueError:
            return None
        pp = next((r["avg_ts"] for r in rows if r.get("n_prompt") and not r.get("n_gen")), 0)
        tg = next((r["avg_ts"] for r in rows if r.get("n_gen") and not r.get("n_prompt")), 0)
        return (pp, tg) if pp and tg else None

    return bench


# -- getting and running it -----------------------------------------------------------------------


def _curl(url: str, dest: Path, run: Run) -> None:
    """Resumable: a broken download goes on where it stopped (`-C -`)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    argv = ["curl", "-fL", "--retry", "5", "-C", "-", "--proto", "=https", "-o", str(part), url]
    if run(argv):
        raise RuntimeError(f"download failed: {url}")
    part.rename(dest)


def download_model(m: Model, store: Path, run: Run = _run) -> None:
    hf = "https://huggingface.co/{}/resolve/main/{}"
    for name in m.files:
        dest = store / m.dir / Path(name).name
        if not dest.exists():
            _curl(hf.format(m.repo, name), dest, run)
    for link, target in m.links.items():  # a file the model expects under a second name
        if not (store / m.dir / link).exists():
            os.link(store / m.dir / target, store / m.dir / link)
    if m.mmproj:
        dest = store / m.dir / f"{m.family}-{m.mmproj}"
        if not dest.exists():
            _curl(hf.format(m.repo, m.mmproj), dest, run)


def install_runtime(name: str, root: Path, run: Run = _run) -> Path:  # pragma: no cover - downloads
    """The pinned llama.cpp build, unpacked to `root/llama-<name>`; its llama-server."""
    home = root / f"llama-{name}"
    if (home / "llama-server").exists():
        return home / "llama-server"
    work = root / f".x-{name}"
    shutil.rmtree(work, ignore_errors=True)
    for url in runtimes()[name]:
        archive = root / Path(url).name
        _curl(url, archive, run)
        (work / "x").mkdir(parents=True, exist_ok=True)
        if run(["tar", "-xzf", str(archive), "-C", str(work / "x")]):
            raise RuntimeError(f"cannot unpack {archive}")
        archive.unlink()
    server = next(work.rglob("llama-server"), None)
    if server is None:
        raise RuntimeError("llama-server not found in the release archive")
    home.mkdir(parents=True, exist_ok=True)
    for f in (p for p in work.rglob("*") if p.is_file()):
        shutil.copy2(f, home / f.name)
    shutil.rmtree(work)
    return home / "llama-server"


def _unit_word(word: str) -> str:
    """One ExecStart word: `%` and `$` kept literal, quoted when it holds spaces or quotes."""
    word = word.replace("%", "%%").replace("$", "$$")
    if word and not any(c in word for c in " \t\"'\\;"):
        return word
    return '"' + word.replace("\\", "\\\\").replace('"', '\\"') + '"'


def unit_text(server: Path, args: Sequence[str]) -> str:
    """The user service that keeps the model served while the user is logged in."""
    return (
        "[Unit]\nDescription=WraithDock local model for opencode (PROF-29)\n\n"
        f"[Service]\nEnvironment=LD_LIBRARY_PATH={server.parent}\n"
        f"ExecStart={' '.join(_unit_word(w) for w in (str(server), *args))}\n"
        "Restart=on-failure\n\n[Install]\nWantedBy=default.target\n"
    )


def wire_opencode(home: Path, m: Model, ctx: int) -> None:
    """opencode gets the served model as provider `wraithdock`; the user's own settings stay."""
    path = home / ".config/opencode/opencode.json"
    data = json.loads(path.read_text()) if path.exists() else {}
    data.setdefault("$schema", "https://opencode.ai/config.json")
    data.setdefault("provider", {})["wraithdock"] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "WraithDock local model",
        "options": {"baseURL": f"http://{HOST}:{PORT}/v1"},
        "models": {m.alias: {"name": m.name, "limit": {"context": ctx, "output": 32768}}},
    }
    data.setdefault("model", f"wraithdock/{m.alias}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def state(home: Path) -> dict[str, Any]:
    path = home / STATE / "state.json"
    return json.loads(path.read_text()) if path.exists() else {"schema": 1, "tuned": {}}


def save_state(home: Path, data: Mapping[str, Any]) -> None:
    path = home / STATE / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**data, "schema": 1}, indent=2) + "\n")


def use(
    home: Path, model_id: str, ctx_text: str, run: Run = _run
) -> int:  # pragma: no cover - downloads and starts the engine; its parts are tested
    m, ctx, hw = find(model_id), context(ctx_text), detect()
    verdict = fit(m, hw, ctx)
    if not verdict.ok:
        print(f"{m.id} at {ctx_text}: {verdict.why}")
        return 2
    if verdict.tight:
        print(f"{m.id} at {ctx_text}: {verdict.why}; it will run, slowly")
    root = home / STATE
    server = install_runtime(runtime_for(m, hw.vendor), root, run)
    download_model(m, root, run)
    st = state(home)
    args = server_args(m, ctx, hw, st.get("tuned", {}), root)
    unit = home / ".config/systemd/user" / UNIT
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(unit_text(server, args))
    wire_opencode(home, m, ctx)
    save_state(home, {**st, "model": m.id, "context": ctx_text})
    run(["systemctl", "--user", "daemon-reload"])
    return run(["systemctl", "--user", "enable", "--now", "--no-block", UNIT])


def listing(hw: Hardware, ctx: int) -> list[str]:
    rows = []
    for m in catalog():
        f = fit(m, hw, ctx)
        state_ = "fits" if f.ok and not f.tight else f.why
        rows.append(f"{m.id:18} {m.name:36} {m.size_gb:7.1f} GB  {m.origin:24} {state_}")
    return rows
