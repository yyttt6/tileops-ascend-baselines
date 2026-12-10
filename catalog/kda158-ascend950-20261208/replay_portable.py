"""Replay one relocatable KDA PyTorch baseline archive using the pinned CI parser."""
import hashlib
import json
import math
import sys
import tarfile
import tempfile
from pathlib import Path
from complete_profile import complete_digest, replay_coverage

def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

archive = Path(sys.argv[1])
with tempfile.TemporaryDirectory() as directory:
    tmp = Path(directory)
    with tarfile.open(archive) as t:
        members = t.getmembers()
        assert len(members) == len({m.name for m in members})
        assert all(m.isfile() and not Path(m.name).is_absolute() and ".." not in Path(m.name).parts for m in members)
        t.extractall(directory,members=members,filter="data")
    record = json.loads((tmp/"result.json").read_bytes())
    assert set(record["files"]) == {p.relative_to(tmp).as_posix() for p in tmp.rglob("*") if p.is_file()} - {"result.json"}
    for relative,expected in record["files"].items():
        assert sha(tmp/relative)==expected,relative
    m = record["measurement"]
    from complete_profile import __file__ as decoder
    assert sha(Path(decoder)) == m["profile_coverage_adapter_sha256"]
    assert record["provider"]=="torch-eager" and record["op"]=="KDAAscFwdOp"
    assert record["correctness"]["checked_outputs"]==record["correctness"]["total_outputs"]==2
    assert (record["warmup"],record["repeats"],record["flush_bytes"])==(3,15,1<<30)
    g=record["guard"]
    assert g["phase"]=="finished" and g["performance_valid"] and g["workload_completed"] and g["exit_code"]==g["workload_exit_code"]==0 and not g["conflict_detected"] and not g["visibility_lost"]
    samples=sorted(tmp.glob("sample-*"))
    assert [s.name for s in samples]==[f"sample-{i:03d}" for i in range(15)]
    records=[dict(path=str(s),complete_sha256=complete_digest(s),result={"latency_ms":value}) for s,value in zip(samples,m["latency_samples_ms"],strict=True)]
    local=tmp/"coverage.json"
    local.write_text(json.dumps(records))
    assert len(replay_coverage(dict(m,profile_coverage_evidence=str(local),repeats=15)))==15
    assert math.isfinite(m["latency_ms"]) and min(m["latency_samples_ms"])>0
    print(json.dumps(dict(case=record["case_id"],archive_sha256=sha(archive),windows=15,device_us=m["latency_ms"]*1000)))
