"""Local conversion from the validated numeric snapshot to vote and hit counts."""
from collections import Counter
import json
from scripts import draw_stability as d, count_replay


def partitions(rows):
    return [sorted(Counter(col).values()) for col in zip(*set(rows))]


def errors(rows, truth):
    return [len(rows), [sum(v[i] != y for v in rows) for i,y in enumerate(truth)]]


def derive():
    s = d.replay.load_snapshot(d.SNAPSHOT, expected_sha256=d.FILE_SHA256)
    d.replay.validate_snapshot(s)
    groups = d.freeze_committees(s["selection"])
    labels = {r["task_id"]: tuple(r["outputs"][d.replay.DOMAIN.index(x)]
                                   for x in d.replay.QUERY_INPUTS)
              for r in s["reference_labels"]["tasks"]}
    out = {}
    for group, tasks in groups.items():
        out[group] = []
        for key, _, rows, _ in tasks:
            truth = labels[key]
            wrong = tuple(v for v in rows if v != truth)
            out[group].append(dict(task=key, responses=errors(wrong, truth),
                                   behaviors=errors(set(wrong), truth),
                                   votes=dict(natural=partitions(rows),
                                              absent=partitions(wrong),
                                              present=partitions(wrong+(truth,)) if wrong else [])))
    return out


if __name__ == '__main__':
    count_replay.DATA.write_text(json.dumps(derive(), sort_keys=True) + '\n')
