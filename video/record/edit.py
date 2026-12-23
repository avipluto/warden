"""Turn a take into assets/app/take.mp4, holding two still moments longer so the captions can be read.
Prints where each mark lands. Usage: python edit.py take1"""
import json
import subprocess
import sys
from pathlib import Path

take = Path(__file__).parent / sys.argv[1]
d = json.loads((take / "frames.json").read_text())
marks = {m["name"]: m["t"] for m in d["marks"]}
frames, t, new, out = d["frames"], 0.0, 0.0, {}
extra = {"home": 1.0, "held": 1.0}       # the longest still after each of these marks
order = sorted(marks.items(), key=lambda m: m[1])
longest = {}
for i, f in enumerate(frames):
    f["at"] = t
    seg = [n for n, v in order if v <= t + 2e-3][-1]
    if seg in extra and f["dur"] > longest.get(seg, (0, 0))[0]:
        longest[seg] = (f["dur"], i)
    t += f["dur"]
for seg, (_, i) in longest.items():
    frames[i]["dur"] += extra[seg]
lines = []
for f in frames:
    for n, v in order:
        if n not in out and v <= f["at"] + 2e-3:
            out[n] = round(new, 2)
    lines.append(f"file 'frames/{f['file']}'\nduration {f['dur']:.4f}\n")
    new += f["dur"]
out["end"] = round(new, 2)
(take / "list.txt").write_text("".join(lines) + f"file 'frames/{frames[-1]['file']}'\n")
print(json.dumps(out))
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(take / "list.txt"),
                "-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-crf", "20", "-preset", "medium", "-g", "30",
                "-an", str(take.parents[1] / "assets/app/take.mp4")], check=True)
