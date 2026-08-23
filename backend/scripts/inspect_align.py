"""抽查合并候选质量（一次性开发脚本）。"""

import json
import random
from pathlib import Path

p = Path(r"..\data\aligned-herb-test2\merge_candidates.jsonl")
rows = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines()]
print(f"合并候选 {len(rows)} 对，抽样 15 条：")
random.seed(42)
for d in random.sample(rows, 15):
    print(f"  {d['a']} ←→ {d['b']}  sim={d['sim']} conf={d['confidence']} [{d['reason'][:32]}]")

semantic = [d for d in rows if d["sim"] < 0.99]
print(f"\n语义合并（非字符等价）{len(semantic)} 对，抽样 12 条：")
for d in random.sample(semantic, min(12, len(semantic))):
    print(f"  {d['a']} ←→ {d['b']}  sim={d['sim']}")
