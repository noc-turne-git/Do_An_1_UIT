"""Read-only, CPU Ollama benchmark using the application's embedding client.

Reads ten local catalog rows; never loads backend/.env or opens a database.
Raw HTTP responses are saved before the existing client validates them.
"""
import argparse
import asyncio
import csv
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import platform
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ai.agents.recommendation.embeddings import embed_texts, embedding_client
from ai.config import AISettings
from scripts.embed_places import place_text
from scripts.import_places_csv import validate_row

MODEL = "qwen3-embedding:0.6b"
COMPOSE = ["docker", "compose", "-f", str(ROOT / "compose.ollama.yaml"), "--profile", "embedding"]


def command(*args, combine=False):
    result = subprocess.run(args, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT if combine else subprocess.PIPE,
                            text=True, encoding="utf-8", timeout=15)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip())
    return result.stdout.strip()


def samples():
    rows = []
    for area in ("ha_noi", "da_nang", "hoi_an", "da_lat", "ho_chi_minh"):
        source = ROOT / "data" / f"places_{area}.csv"
        with source.open(encoding="utf-8-sig", newline="") as stream:
            for index, row in enumerate(csv.DictReader(stream)):
                if index == 2:
                    break
                validated = validate_row(row)
                content = place_text(validated)
                rows.append({"place_id": validated["place_id"], "name": validated["name"],
                             "source": str(source.relative_to(ROOT)), "text": content,
                             "characters": len(content), "utf8_bytes": len(content.encode("utf-8")),
                             "sha256": sha256(content.encode("utf-8")).hexdigest()})
    if len(rows) != 10 or len({row["place_id"] for row in rows}) != 10:
        raise ValueError("Benchmark requires ten unique catalog places")
    return rows


def stats(values):
    ordered = sorted(values)
    return {"count": len(values), "mean_ms": sum(values) / len(values),
            "p50_ms": ordered[math.ceil(.50 * len(values)) - 1],
            "p95_ms": ordered[math.ceil(.95 * len(values)) - 1],
            "min_ms": ordered[0], "max_ms": ordered[-1]}


def memory(container):
    raw = command("docker", "exec", container, "sh", "-c",
                  "for f in memory.current memory.peak memory.swap.current memory.events memory.stat cpu.stat; "
                  'do echo "$f"; cat "/sys/fs/cgroup/$f"; done')
    parsed = {}
    section = None
    for line in raw.splitlines():
        if line.startswith(("memory.", "cpu.")):
            section = line
            parsed[section] = {}
        elif section in {"memory.current", "memory.peak", "memory.swap.current"}:
            parsed[section] = int(line)
        else:
            key, value = line.split()
            parsed[section][key] = int(value)
    parsed["working_set_bytes"] = max(
        0, parsed["memory.current"] - parsed["memory.stat"].get("inactive_file", 0))
    return parsed


async def benchmark(args, report, save):
    import httpx

    container = command(*COMPOSE, "ps", "-q", "ollama")
    if not container:
        raise RuntimeError("Start the embedding Compose profile first")
    inspection = json.loads(command("docker", "inspect", container))[0]
    host = inspection["HostConfig"]
    if host["DeviceRequests"] or host["Devices"] or host["Runtime"] == "nvidia":
        raise RuntimeError("Benchmark requires a CPU-only container without GPU devices")
    report["container"] = {"id": container, "image_id": inspection["Image"],
                           "image": inspection["Config"]["Image"], "cpus": host["NanoCpus"] / 1e9,
                           "memory_limit_bytes": host["Memory"], "memory_swap_limit_bytes": host["MemorySwap"],
                           "device_requests": host["DeviceRequests"], "devices": host["Devices"]}
    report["image_digests"] = json.loads(command("docker", "image", "inspect", "--format", "{{json .RepoDigests}}",
                                                inspection["Image"]))
    report["runtime_package"] = command("docker", "exec", container, "apk", "list", "--installed", "ollama")
    report["alpine_release"] = command("docker", "exec", container, "cat", "/etc/alpine-release")
    report["background_containers"] = command("docker", "ps", "--format", "{{.Names}}\t{{.Image}}")
    report["docker_vm"] = json.loads(command("docker", "info", "--format",
                                            '{"cpus":{{.NCPU}},"memory_bytes":{{.MemTotal}}}'))
    if platform.system() == "Windows":
        report["host_memory_before"] = json.loads(command(
            "powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_OperatingSystem | "
            "Select-Object TotalVisibleMemorySize,FreePhysicalMemory | ConvertTo-Json -Compress"))
        report["host_cpu"] = json.loads(command(
            "powershell", "-NoProfile", "-Command",
            "Get-CimInstance Win32_Processor | "
            "Select-Object Name,NumberOfCores,NumberOfLogicalProcessors | ConvertTo-Json -Compress"))
    # Fresh unloaded model for cold latency; this affects only the isolated service.
    async with httpx.AsyncClient(base_url=args.base_url.removesuffix("/v1"), timeout=30) as control:
        version = await control.get("/api/version")
        version.raise_for_status()
        report["ollama_version"] = version.json()
        model_info = await control.post("/api/show", json={"model": MODEL})
        model_info.raise_for_status()
        report["model_info"] = model_info.json()
        tags = await control.get("/api/tags")
        tags.raise_for_status()
        report["model_tags"] = tags.json()
        unload = await control.post("/api/embed", json={"model": MODEL, "input": [], "keep_alive": 0})
        unload.raise_for_status()
        for _ in range(100):
            running = await control.get("/api/ps")
            running.raise_for_status()
            if not running.json().get("models"):
                break
            await asyncio.sleep(.1)
        else:
            raise RuntimeError("Model did not unload; cold timing would be invalid")
        report["baseline_unloaded"] = await asyncio.to_thread(memory, container)
        report["memory_samples"] = []
        stop = asyncio.Event()

        async def monitor():
            while not stop.is_set():
                sample = await asyncio.to_thread(memory, container)
                report["memory_samples"].append({"elapsed_seconds": perf_counter() - started, **sample})
                save()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=.5)
                except TimeoutError:
                    pass

        settings = AISettings(place_recommendation_enabled=False, place_embedding_model=MODEL,
                              place_embedding_base_url=args.base_url, place_embedding_api_key="ollama",
                              place_embedding_dimensions=1024, llm_timeout_seconds=args.timeout,
                              disable_execution_timeouts=False)
        started = perf_counter()
        sampler = asyncio.create_task(monitor())
        active = "setup"
        response_counter = 0

        async def raw_response(response):
            nonlocal response_counter
            body = await response.aread()
            response_counter += 1
            path = args.output / f"response-{response_counter:03d}.json"
            path.write_bytes(body)
            request_path = args.output / f"request-{response_counter:03d}.json"
            request_path.write_bytes(response.request.content)
            report["http_responses"].append({"phase": active, "status": response.status_code,
                                             "path": path.name, "request_path": request_path.name,
                                             "sha256": sha256(body).hexdigest()})
            save()

        async def measured(client, phase, selected, repeat):
            nonlocal active
            active = phase
            begin = perf_counter()
            vectors = await embed_texts(client, settings, [row["text"] for row in selected])
            elapsed = (perf_counter() - begin) * 1000
            record = {"phase": phase, "repeat": repeat, "place_ids": [row["place_id"] for row in selected],
                      "latency_ms": elapsed, "amortized_ms_per_place": elapsed / len(selected),
                      "dimensions": [len(vector) for vector in vectors],
                      "l2_norms": [math.sqrt(sum(value * value for value in vector)) for vector in vectors]}
            report["measurements"].append(record)
            save()

        try:
            async with embedding_client(settings) as client:
                client._client.event_hooks["response"].append(raw_response)
                await measured(client, "cold_single", report["samples"][:1], 0)
                for repeat in range(args.rounds):
                    for row in report["samples"]:
                        await measured(client, "warm_single", [row], repeat)
                for repeat in range(args.rounds):
                    await measured(client, "warm_batch_10", report["samples"], repeat)
            report["running_models"] = (await control.get("/api/ps")).json()
            models = report["running_models"].get("models", [])
            if len(models) != 1 or models[0].get("size_vram") != 0:
                raise RuntimeError("Could not verify model resident on CPU with zero VRAM")
        finally:
            stop.set()
            await sampler
            report["final_memory"] = await asyncio.to_thread(memory, container)
            report["container_state"] = json.loads(command("docker", "inspect", "--format", "{{json .State}}", container))
            (args.output / "ollama.log").write_text(command("docker", "logs", container, combine=True), encoding="utf-8")
        report["latency"] = {phase: stats([row["latency_ms"] for row in report["measurements"]
                                           if row["phase"] == phase])
                             for phase in ("cold_single", "warm_single", "warm_batch_10")}
        report["per_place_warm"] = {
            row["place_id"]: stats([entry["latency_ms"] for entry in report["measurements"]
                                    if entry["phase"] == "warm_single" and entry["place_ids"] == [row["place_id"]]])
            for row in report["samples"]}
        for phase in ("warm_single", "warm_batch_10"):
            entries = [entry for entry in report["measurements"] if entry["phase"] == phase]
            report["latency"][phase]["places_per_second"] = sum(len(row["place_ids"]) for row in entries) / (
                sum(row["latency_ms"] for row in entries) / 1000)
        report["peak_working_set_bytes"] = max(row["working_set_bytes"] for row in report["memory_samples"])
        report["peak_anon_bytes"] = max(row["memory.stat"]["anon"] for row in report["memory_samples"])
        report["oom_kill_delta"] = (report["final_memory"]["memory.events"]["oom_kill"]
                                    - report["baseline_unloaded"]["memory.events"]["oom_kill"])
        if report["oom_kill_delta"] or report["container_state"]["OOMKilled"]:
            raise RuntimeError("OOM detected during benchmark")
        report["status"] = "passed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    parser.add_argument("--output", type=Path, required=True, help="New directory for raw responses and measurements")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    args.base_url = args.base_url.rstrip("/")
    if args.base_url not in {"http://127.0.0.1:11434/v1", "http://localhost:11434/v1"}:
        parser.error("Use the isolated local Compose endpoint on port 11434")
    if not 1 <= args.rounds <= 10 or args.timeout <= 0:
        parser.error("rounds must be 1..10 and timeout must be positive")
    args.output.mkdir(parents=True, exist_ok=False)
    report = {"status": "running", "started_at": datetime.now(timezone.utc).isoformat(),
              "model": MODEL, "base_url": args.base_url, "dimensions_requested": 1024,
              "rounds": args.rounds, "quantile_method": "nearest-rank", "python": platform.python_version(),
              "database_access": "none", "samples": samples(), "measurements": [], "http_responses": []}

    def save():
        (args.output / "benchmark.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    save()
    try:
        asyncio.run(benchmark(args, report, save))
    except Exception as exc:
        report.update(status="failed", error={"type": type(exc).__name__, "message": str(exc)})
        raise
    finally:
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        save()
    print(json.dumps({"status": report["status"], "latency": report["latency"],
                      "peak_working_set_bytes": report["peak_working_set_bytes"],
                      "report": str(args.output / "benchmark.json")}, indent=2))


if __name__ == "__main__":
    main()
