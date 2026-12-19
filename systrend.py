"""A day of system readings, one point a minute, for the settings charts.

Readings are averaged into minutes as they arrive. A minute nobody measured (Mac
asleep, server down) stays missing and is served as None, so a chart shows a gap
instead of a line drawn through time nobody saw."""
import json
import os
import time

KEEP = 24 * 3600
PATH = os.path.expanduser("~/Library/Caches/cc-dispatch/systrend.json")
METRICS = ("cpu", "mem", "temp", "bat", "charging")
# name -> (span, seconds per point)
WINDOWS = {"hour": (3600, 60), "day": (KEEP, 900)}


class Trend:
    def __init__(self, path=PATH):
        self.path = path
        self.minutes = {}                  # epoch minute -> {metric: [sum, count]}

    def load(self, now=None):
        now = now or time.time()
        try:
            with open(self.path) as fh:
                raw = json.load(fh)
            self.minutes = {
                int(k): {m: [float(v[0]), int(v[1])] for m, v in row.items()
                         if m in METRICS and int(v[1]) > 0}
                for k, row in raw.items() if now - KEEP <= int(k) * 60 <= now}
        except (OSError, ValueError, TypeError, AttributeError, IndexError):
            self.minutes = {}
        return self

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp, "w") as fh:
            json.dump(self.minutes, fh, separators=(",", ":"))
        os.replace(tmp, self.path)

    def add(self, now=None, **readings):
        now = now or time.time()
        row = self.minutes.setdefault(int(now // 60), {})
        for name, value in readings.items():
            if name in METRICS and value is not None:
                cell = row.setdefault(name, [0.0, 0])
                cell[0] += float(value)
                cell[1] += 1
        oldest = (now - KEEP) // 60
        for k in [k for k in self.minutes if k < oldest]:
            del self.minutes[k]

    def window(self, span, step, now=None):
        """Points oldest first, plus the lowest, average and highest minute."""
        now = now or time.time()
        last = int(now // step)                           # the point now falls in
        count, per = span // step, step // 60
        out = {"step": step, "start": (last - count + 1) * step}
        for name in METRICS:
            points, seen = [], []
            for p in range(last - count + 1, last + 1):
                cells = [self.minutes[m][name] for m in range(p * per, (p + 1) * per)
                         if name in self.minutes.get(m, ())]
                seen += [s / n for s, n in cells]
                total = sum(n for _, n in cells)
                points.append(round(sum(s for s, _ in cells) / total, 1) if total else None)
            out[name] = points
            if seen and name != "charging":
                out[name + "_stats"] = {"min": round(min(seen), 1), "max": round(max(seen), 1),
                                        "avg": round(sum(seen) / len(seen), 1)}
        return out

    def payload(self, now=None):
        return {k: self.window(span, step, now) for k, (span, step) in WINDOWS.items()}
