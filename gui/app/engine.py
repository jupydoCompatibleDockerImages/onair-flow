"""
Job engine: runs single modules and workflows (DAG of modules) as sibling docker containers.

The GUI container talks to the host docker daemon through /var/run/docker.sock and sees the
data root at the *same path* as the host, so the -v host:container mounts it builds are valid
for the host daemon (no docker-in-docker, no copies).
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

from bala import Bala, BalaError, build_command, collect_outputs, planned_outputs


def module_memory() -> dict[str, str]:
    out = {}
    for item in os.environ.get("ONAIR_MODULE_MEMORY", "").split(","):
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.strip()] = v.strip()
    return out


class Engine:
    def __init__(self, data_root: Path, registry, max_running=lambda: 4):
        self.root = data_root
        self.registry = registry                 # callable: module_id -> Bala
        self.state_dir = data_root / ".onair" / "jobs"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()
        self.max_parallel = int(os.environ.get("ONAIR_MAX_PARALLEL", "2"))
        # global limit on containers running at the same time (all users, all jobs)
        self.slots = threading.Semaphore(int(os.environ.get("ONAIR_MAX_CONTAINERS", "4")))
        self.max_running = max_running          # analyses running at the same time on the server
        self.sched_lock = threading.Lock()
        self._load()

    # ── persistence ──
    def _load(self):
        for f in sorted(self.state_dir.glob("*.json")):
            try:
                j = json.loads(f.read_text())
            except Exception:
                continue
            if j.get("status") == "running":
                j["status"] = "interrupted"       # queued jobs stay queued and restart below
            self.jobs[j["id"]] = j

    def _save(self, job):
        (self.state_dir / f"{job['id']}.json").write_text(json.dumps(job, indent=1))

    def log_path(self, job_id: str) -> Path:
        return self.state_dir / f"{job_id}.log"

    def _log(self, job, text: str):
        with open(self.log_path(job["id"]), "a") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")

    def start_scheduler(self):
        def loop():
            while True:
                self.schedule()
                time.sleep(3)
        threading.Thread(target=loop, daemon=True).start()

    def schedule(self):
        """Start queued jobs: highest priority first, then oldest, within the owner's limit and the server limit."""
        with self.sched_lock:
            running = [j for j in self.jobs.values() if j["status"] == "running"]
            per_owner: dict[str, int] = defaultdict(int)
            for j in running:
                per_owner[j.get("owner", "")] += 1
            free = self.max_running() - len(running)
            for j in self.queue():
                if free <= 0:
                    break
                if j.get("cancel"):
                    j["status"] = "cancelled"
                    self._save(j)
                    continue
                if per_owner[j.get("owner", "")] >= max(1, int(j.get("max_jobs", 1))):
                    continue
                per_owner[j.get("owner", "")] += 1
                free -= 1
                j["status"] = "running"
                j["started"] = time.time()
                self._save(j)
                threading.Thread(target=self._run, args=(j,), daemon=True).start()

    def queue(self) -> list[dict]:
        q = [j for j in self.jobs.values() if j["status"] == "queued"]
        return sorted(q, key=lambda j: (-int(j.get("priority", 0)), j["created"]))

    def queue_position(self, job_id: str) -> int | None:
        for i, j in enumerate(self.queue(), 1):
            if j["id"] == job_id:
                return i
        return None

    def set_limits(self, owner: str, max_jobs: int, priority: int):
        """Apply a plan change to the owner's queued jobs."""
        for j in self.jobs.values():
            if j.get("owner") == owner and j["status"] == "queued":
                j["max_jobs"], j["priority"] = max_jobs, priority
                self._save(j)

    def list(self):
        return sorted(self.jobs.values(), key=lambda j: j["created"], reverse=True)

    # ── public API ──
    def submit_module(self, module_id: str, values: dict, label: str = "", owner: str = "", run_root: Path | None = None,
                      limits: tuple[int, int] = (1, 0)) -> dict:
        b = self.registry(module_id)
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        run_dir = (run_root or self.root / "runs") / jid
        nodes = [{"id": "n1", "module": module_id, "label": label or b.name, "values": values}]
        return self._submit(jid, "module", label or b.name, nodes, [], run_dir, owner, limits)

    def submit_workflow(self, wf: dict, owner: str = "", run_root: Path | None = None, run_name: str = "",
                        limits: tuple[int, int] = (1, 0)) -> dict:
        jid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        run_dir = (run_root or self.root / "runs") / (run_name or jid)
        return self._submit(jid, "workflow", wf.get("name") or "workflow", wf["nodes"], wf.get("edges", []), run_dir, owner, limits)

    def cancel(self, job_id: str):
        job = self.jobs.get(job_id)
        if not job or job["status"] not in ("running", "queued"):
            return
        job["cancel"] = True
        if job["status"] == "queued":
            job["status"] = "cancelled"
            self._save(job)
            return
        for n in job["nodes"]:
            if n.get("status") == "running":
                subprocess.run(["docker", "kill", n["container"]], capture_output=True)

    # ── internals ──
    def _submit(self, jid, kind, name, nodes, edges, run_dir, owner="", limits=(1, 0)):
        order = self._toposort(nodes, edges)
        job = {
            "id": jid, "kind": kind, "name": name, "owner": owner, "status": "queued", "created": time.time(),
            "max_jobs": limits[0], "priority": limits[1],
            "run_dir": str(run_dir), "edges": edges,
            "nodes": [dict(n, label=n.get("label") or n["module"].split("/")[-1], status="pending",
                           container=f"onair_{jid}_{n['id']}".replace(":", "_"))
                      for n in order],
        }
        with self.lock:
            self.jobs[jid] = job
        self._save(job)
        self.schedule()
        return job

    @staticmethod
    def _toposort(nodes, edges):
        ids = {n["id"]: n for n in nodes}
        indeg, nxt = defaultdict(int), defaultdict(list)
        for e in edges:
            nxt[e["from"]].append(e["to"])
            indeg[e["to"]] += 1
        q = deque(n["id"] for n in nodes if indeg[n["id"]] == 0)
        out = []
        while q:
            i = q.popleft()
            out.append(ids[i])
            for j in nxt[i]:
                indeg[j] -= 1
                if indeg[j] == 0:
                    q.append(j)
        if len(out) != len(nodes):
            raise BalaError("the workflow contains a cycle")
        return out

    def _resolve(self, job, node, b: Bala, outputs: dict) -> dict:
        """Fill paths: explicit values, upstream outputs (edges), defaults under the run dir."""
        node_dir = Path(job["run_dir"]) / f"{node['id']}_{b.name}"
        vals = {k.lower(): v for k, v in (node.get("values") or {}).items()}
        for e in job["edges"]:
            if e["to"] != node["id"]:
                continue
            src = outputs[e["from"]][e["from_port"]]
            target = b.item(e["to_port"])
            if isinstance(src, list):          # collection: a folder input gets the folder holding it
                if target is not None and target.kind == "directory":
                    parents = {str(Path(p).parent) for p in src}
                    if len(parents) != 1:
                        raise BalaError(f"{e['from_port']}: the collection spans several folders")
                    src = parents.pop()
                elif len(src) == 1:
                    src = src[0]
                else:
                    raise BalaError(f"{e['from_port']} is a collection of {len(src)} files, "
                                    f"it cannot go into the single file input '{e['to_port']}'")
            sub = (e.get("subpath") or "").strip("/")
            vals[e["to_port"]] = str(Path(src) / sub) if sub else src
        for it in b.items:
            if it.kind != "directory":
                continue
            if it.name == "workdir":
                vals["workdir"] = str(node_dir / "workDir")
            elif it.is_output and not vals.get(it.name):
                vals[it.name] = str(node_dir / it.name)
        return vals

    def node_log_path(self, job_id: str, node_id: str) -> Path:
        return self.state_dir / f"{job_id}.{node_id}.log"

    def _run_node(self, job, node, outputs):
        log = self.node_log_path(job["id"], node["id"])
        with open(log, "a") as fh:
            try:
                b = self.registry(node["module"])
                vals = self._resolve(job, node, b, outputs)
                argv, _ = build_command(b, vals, node["container"])
                # resource caps for every container (shared machines): ONAIR_MAX_MEMORY e.g. 16g, ONAIR_MAX_CPUS e.g. 6;
                # modules that need more (e.g. a large STAR index) get their own: ONAIR_MODULE_MEMORY="module_id=64g,..."
                caps = []
                mem = module_memory().get(node["module"]) or os.environ.get("ONAIR_MAX_MEMORY")
                if mem:
                    caps += ["--memory", mem, "--memory-swap", mem]
                if os.environ.get("ONAIR_MAX_CPUS"):
                    caps += ["--cpus", os.environ["ONAIR_MAX_CPUS"]]
                argv = argv[:2] + caps + argv[2:]
                node["resolved"] = vals
                node["outputs"] = {i.name: vals[i.name] for i in b.items if i.kind == "directory" and i.is_output}
                node["outputs"].update(planned_outputs(b, vals))
                fh.write(f"===== [{node['label']}] {b.name} =====\n$ " + " ".join(argv) + "\n")
                fh.flush()
                if not self.slots.acquire(blocking=False):
                    node["status"] = "queued"
                    fh.write("[runner] waiting for a free slot (ONAIR_MAX_CONTAINERS)\n")
                    fh.flush()
                    self.slots.acquire()
                    node["status"] = "running"
                    node["started"] = time.time()
                try:
                    rc = subprocess.run(argv, stdout=fh, stderr=subprocess.STDOUT).returncode
                finally:
                    self.slots.release()
                if rc == 0:
                    # declared [output] files must exist (and be unambiguous) before downstream steps start
                    node["outputs"].update(collect_outputs(b, vals))
                    fh.write("[runner] outputs: " + ", ".join(f"{k}={v}" for k, v in node["outputs"].items()) + "\n")
                node["returncode"] = rc
                node["status"] = "done" if rc == 0 else ("cancelled" if job.get("cancel") else "error")
            except Exception as exc:  # noqa: BLE001 - surface any failure in the node log
                node["status"] = "error"
                fh.write(f"[runner] {exc}\n")
        node["ended"] = time.time()

    def _run(self, job):
        """Start every node whose upstream nodes are done, up to max_parallel at a time."""
        outputs: dict[str, dict] = {}
        ups = defaultdict(set)
        for e in job["edges"]:
            ups[e["to"]].add(e["from"])
        threads: dict[str, threading.Thread] = {}
        while True:
            by_id = {n["id"]: n for n in job["nodes"]}
            for n in job["nodes"]:
                if n["status"] != "pending":
                    continue
                up = [by_id[u]["status"] for u in ups[n["id"]]]
                if job.get("cancel"):
                    n["status"] = "cancelled"
                elif any(s in ("error", "skipped", "cancelled") for s in up):
                    n["status"] = "skipped"
                elif all(s == "done" for s in up) and len(threads) < self.max_parallel:
                    for u in ups[n["id"]]:
                        outputs[u] = by_id[u]["outputs"]
                    n["status"] = "running"
                    n["started"] = time.time()
                    t = threading.Thread(target=self._run_node, args=(job, n, dict(outputs)), daemon=True)
                    threads[n["id"]] = t
                    t.start()
            self._save(job)
            for nid in [i for i, t in threads.items() if not t.is_alive()]:
                del threads[nid]
            if not threads and not any(n["status"] == "pending" for n in job["nodes"]):
                break
            time.sleep(1)
        ok = all(n["status"] == "done" for n in job["nodes"])
        job["status"] = "done" if ok else ("cancelled" if job.get("cancel") else "error")
        job["ended"] = time.time()
        self._save(job)
