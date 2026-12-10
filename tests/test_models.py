"""Local models for opencode on the node (PROF-29): catalog, fit, engine flags, tuning, wiring."""

from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from wraithdock.node import models

GIB = 1024**3


def hw(ram_gb: float = 64, vram_gb: float = 16, vendor: str = "nvidia") -> models.Hardware:
    gpus = (models.Gpu(vendor, "card", int(vram_gb * 1024)),) if vram_gb else ()
    return models.Hardware(ram_gb=ram_gb, threads=16, cores=8, gpus=gpus)


def test_the_catalog_carries_the_measured_models_and_their_quants() -> None:
    found = {m.id: m for m in models.catalog()}
    assert {"bonsai", "qwen4", "q38", "q38-lite", "glm-flash", "deepseek-flash", "inkling"} <= set(
        found
    )
    assert found["q38"].family == found["q38-lite"].family  # one model, two quants to choose
    assert found["bonsai"].runtime == "prism" and "draft-mtp" in found["bonsai"].extra  # MTP
    assert set(models.runtimes()) == {"vulkan", "cuda", "prism", "prism-vulkan"}
    assert all(u.startswith("https://github.com/") for us in models.runtimes().values() for u in us)


def test_hardware_comes_from_nvidia_smi_and_amd_sysfs() -> None:
    nv = models.parse_nvidia_smi("0, NVIDIA RTX A5000 Laptop GPU, 16384, 580.12\n")
    assert nv == [models.Gpu("nvidia", "NVIDIA RTX A5000 Laptop GPU", 16384)]
    amd = models.parse_amd_sysfs(
        [
            {"vendor": "0x1002", "device": "0x744c", "vram": str(24 * GIB), "name": "RX 7900"},
            {"vendor": "0x1002", "device": "0x1638", "vram": str(512 * 1024**2), "name": "iGPU"},
            {"vendor": "0x8086", "device": "0x1", "vram": str(16 * GIB), "name": "Arc"},
        ]
    )
    assert amd == [models.Gpu("amd", "RX 7900", 24 * 1024)]  # integrated and others left out
    # NVML broken after a driver update: a CUDA llama.cpp build still lists the card
    cuda = (
        "ggml_cuda_init: found 1 CUDA devices:\n"
        "  CUDA0: NVIDIA RTX A5000 Laptop GPU (16035 MiB, 1409 MiB free)\n"
    )
    assert models.parse_cuda_devices(cuda) == [
        models.Gpu("nvidia", "NVIDIA RTX A5000 Laptop GPU", 16035)
    ]


def test_contexts_are_256k_512k_or_1m_and_cost_cache_memory() -> None:
    m = {m.id: m for m in models.catalog()}
    assert models.CONTEXTS == {"256k": 262144, "512k": 524288, "1m": 1048576}
    q38, qwen4 = m["q38"], m["qwen4"]
    assert models.ram_need_gb(q38, 1048576) > models.ram_need_gb(q38, 262144) + 25  # 35 KiB/token
    assert models.yarn(q38, 524288) == 2 and models.yarn(qwen4, 1048576) == 1  # native 1M
    args = models.server_args(q38, 524288, hw(), {}, Path("/m"))
    assert args[args.index("--ctx-size") + 1] == "524288"
    assert args[args.index("--rope-scale") + 1] == "2" and "yarn" in args


def test_a_model_fits_or_says_why_not() -> None:
    m = {m.id: m for m in models.catalog()}
    assert models.fit(m["bonsai"], hw(vram_gb=8), 262144).why == "needs 15+ GB VRAM"
    assert models.fit(m["bonsai"], hw(), 262144).ok
    assert not models.fit(m["deepseek41-coder"], hw(ram_gb=32), 262144).ok
    tight = models.fit(m["q38"], hw(ram_gb=40, vram_gb=0), 262144)
    assert tight.ok and tight.tight  # weights in RAM + no GPU: runs, slowly
    assert models.runtime_for(m["bonsai"], "amd") == "prism-vulkan"
    assert models.runtime_for(m["inkling"], "amd") == "vulkan"  # CUDA builds need NVIDIA


def test_engine_flags_pin_threads_and_carry_each_models_own_settings() -> None:
    m = {m.id: m for m in models.catalog()}
    args = models.server_args(m["bonsai"], 262144, hw(), {}, Path("/m"))
    assert args[args.index("--host") + 1] == "127.0.0.1"  # never on the network
    assert args[args.index("--threads") + 1] == "8"  # physical cores, not SMT siblings
    assert "--cpu-strict" in args and "--prio" in args  # threads pinned and raised
    assert args[args.index("--gpu-layers") + 1] == "all"  # made to sit wholly in VRAM
    assert args[args.index("--cache-type-v") + 1] == "q4_0"
    i = args.index("--temp")
    assert args[i : i + 6] == ["--temp", "1.0", "--top-p", "0.95", "--top-k", "20"]  # its card
    tuned = models.server_args(
        m["next"], 262144, hw(), {"next": {"ubatch": 2048, "ncmoe": 12}}, Path("/m")
    )
    assert tuned[tuned.index("--ubatch-size") + 1] == "2048"
    assert tuned[tuned.index("--n-cpu-moe") + 1] == "12"
    assert "--fit" in tuned  # split between GPU and CPU worked out by llama.cpp


def _gguf(path: Path, blocks: int) -> None:
    def s(text: str) -> bytes:
        return struct.pack("<Q", len(text)) + text.encode()

    data = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", 2)
    data += s("general.name") + struct.pack("<I", 8) + s("x")
    data += s("qwen3moe.block_count") + struct.pack("<I", 4) + struct.pack("<I", blocks)
    path.write_bytes(data)


def test_tuning_benches_batch_sizes_and_cpu_experts_and_keeps_the_fastest_turn(
    tmp_path: Path,
) -> None:
    gguf = tmp_path / "m.gguf"
    _gguf(gguf, 48)
    assert models.gguf_block_count(gguf) == 48
    m = {m.id: m for m in models.catalog()}["coder30"]
    seen: list[tuple[int, int]] = []

    def bench(ubatch: int, ncmoe: int) -> tuple[float, float] | None:
        seen.append((ubatch, ncmoe))
        if ubatch == 4096:
            return None  # did not fit
        return (1000.0 + ubatch / 4, 40.0 - abs(ncmoe - 12))

    best = models.tune(m, hw(), 48, bench)
    assert {u for u, _ in seen} == {1024, 2048, 4096} and len({n for _, n in seen}) > 1  # MoE
    assert best["ubatch"] == 2048 and best["ncmoe"] == 12


def test_using_a_model_downloads_it_resumably_and_wires_opencode(
    tmp_path: Path,
) -> None:
    m = {m.id: m for m in models.catalog()}["q38"]
    calls: list[list[str]] = []

    def run(argv: list[str]) -> int:
        calls.append(argv)
        if argv[0] == "curl":
            Path(argv[argv.index("-o") + 1]).write_bytes(b"x")
        return 0

    store = tmp_path / "models"
    models.download_model(m, store, run)
    curl = [c for c in calls if c[0] == "curl"]
    assert len(curl) == 2  # weights and the vision projector
    assert "-C" in curl[0] and curl[0][curl[0].index("-C") + 1] == "-"  # resumes
    assert curl[0][-1] == (
        "https://huggingface.co/unsloth/Qwen3.8-27B-GGUF/resolve/main/Qwen3.8-27B-UD-Q4_K_XL.gguf"
    )
    assert (store / "Qwen3.8-27B-UD-Q4_K_XL.gguf").exists()
    calls.clear()
    models.download_model(m, store, run)
    assert not calls  # already there

    home = tmp_path / "home"
    conf = home / ".config/opencode/opencode.json"
    conf.parent.mkdir(parents=True)
    conf.write_text(json.dumps({"model": "anthropic/claude", "provider": {"mine": {}}}))
    models.wire_opencode(home, m, 524288)
    data = json.loads(conf.read_text())
    local = data["provider"]["wraithdock"]
    assert local["options"]["baseURL"] == "http://127.0.0.1:8081/v1"
    assert local["models"]["qwen3.8-27b"]["limit"]["context"] == 524288
    assert data["model"] == "anthropic/claude" and "mine" in data["provider"]  # the user's own

    unit = models.unit_text(
        Path("/x/llama-vulkan/llama-server"), ["--model", "/m/a b.gguf", "--x", '{"a": "50%$"}']
    )
    assert 'ExecStart=/x/llama-vulkan/llama-server --model "/m/a b.gguf" ' in unit
    assert '"{\\"a\\": \\"50%%$$\\"}"' in unit  # systemd's quoting, specifiers and variables
    assert "LD_LIBRARY_PATH=/x/llama-vulkan" in unit


@pytest.mark.parametrize("bad", ["2m", "", "128k"])
def test_only_the_offered_contexts_are_accepted(bad: str) -> None:
    with pytest.raises(ValueError, match="256k, 512k or 1m"):
        models.context(bad)
