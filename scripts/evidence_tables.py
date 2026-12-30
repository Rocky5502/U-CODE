"""Cross-check matched populations and build the supplement and tidy CSV from the same values."""
import argparse
import csv
from fractions import Fraction as F
import io
import json
from scripts.common_support import OUT

BASE = OUT.parent
STUDIES = ("task_uncertainty", "width_attribution", "placebo_study", "new_patterns", "balanced_donors",
           "ranking_control", "window_study", "common_support", "cf_replication", "mbpp_control",
           "mbpp_balance", "count_boundary", "livebench")


def point(x):
    return f"{float(x):+.2f}"


def read(name):
    return json.loads((BASE / (name + ".json")).read_bytes())


def build():
    raw = {name: read(name) for name in STUDIES}
    lines = []
    macros = {}

    def save(panel, row):
        macros.setdefault(panel, []).append(row)

    def record(data, n, metric, value, unit="pp"):
        lines.append([data, n['tasks'], n['masks'], metric, unit, str(value), f"{float(value):.6f}"])

    for dataset, short in (("CodeContests","CC"), ("LiveCodeBench","LCB")):
        def dataset_report(name):
            x = raw[name]
            return x.get("datasets", x)[dataset]
        s = dataset_report("common_support")
        t = dataset_report("task_uncertainty")
        w = dataset_report("width_attribution")
        p = dataset_report("placebo_study")
        balanced = dataset_report("balanced_donors")
        if set(s["details"]) != set(balanced["task_effects"]):
            raise ValueError("mismatched donor recipients")
        record(dataset,s,"balanced_donors_inserted_minus_removed",100*F(balanced["gain"]))
        rank = dataset_report("ranking_control")
        window = dataset_report("window_study")
        new = dataset_report("new_patterns")
        for v in (t,w,p,balanced,rank,window["base"],new["eligibility"]["common_support"]):
            if any(v[k] != s[k] for k in ("tasks","masks")):
                raise ValueError("mismatched denominators")
        if set(s["details"]) != set(t["task_effects_pp"]) or set(s["details"]) != set(p["details"]):
            raise ValueError("mismatched problem identities")
        for name in ("observed","inserted"):
            label = name + "_minus_removed"
            delta = 100*(F(s["rates"][name])-F(s["rates"]["removed"]))
            eff = t["effects"][label]
            if (delta != F(w["effects_pp"][label]) or abs(float(delta)-eff["mean_pp"])>1e-9
                    or delta != 100*(F(p["rates"]["same_problem_"+name])-F(p["rates"]["same_problem_removed"]))):
                raise ValueError("inconsistent paired gains")
            lo, hi = eff["bootstrap_95_pp"]
            save("Intervals", [short, name.capitalize(), s["tasks"], s["masks"], point(delta),
                               f"[{lo:.2f}, {hi:.2f}]", eff["positive"], eff["tied"], eff["negative"]])
            record(dataset,s,label,delta)
            for k,val in (("lower",lo),("upper",hi)):
                record(dataset,s,label+"_bootstrap_"+k,val)
        for name in ("placebo_inserted_minus_removed","same_minus_placebo_insertion_gain"):
            record(dataset,s,name,100*F(p["effects"][name]["mean"]))
        for width, v in w["by_width"].items():
            obs, ins = (v["contribution_pp"][x+"_minus_removed"] for x in ("observed","inserted"))
            frac = 100*F(v["share_of_gain"]["observed_minus_removed"])
            save("Widths",[short,width,v["source_masks"],f"{100*float(F(v['mass'])):.2f}",
                           point(F(obs)),point(F(ins)),f"{float(frac):.2f}"])
            record(dataset,s,"width_"+width+"_observed_share",frac,"percent")
        for arm in ("observed","removed","inserted"):
            per = rank["results"][arm]
            if F(per["uniform"]["gini"]) != F(s["rates"][arm]):
                raise ValueError("changed ranking target")
            contrasts = [100*F(per[key]["gain"]) for key in ("earliest","uniform","latest")]
            save("Rank",[short,arm.capitalize(),*[point(v) for v in contrasts]])
            record(dataset,s,arm+"_gini_minus_any_uniform_ties",contrasts[1])
        count = new["eligibility"]["paired"]
        for subset,text in (("all_wrong","All"),("new_patterns","New")):
            gains = [100*F(new["effects"][subset][a+"_minus_removed"]["macro_mean"])
                     for a in ("observed","inserted")]
            save("Patterns",[short,text,count["tasks"],count["masks"],count["ordered_pair_masks"],
                             *[point(v) for v in gains]])
            for arm, gain in zip(("observed","inserted"),gains):
                record(dataset,count,subset+"_"+arm+"_minus_removed",gain)
        for label,z in window["windows"].items():
            values = []
            for frame in ("reduced","eight_on_reduced_masks"):
                x = z[frame]
                for measure in ("observed_minus_oracle","removed_minus_oracle","inserted_minus_removed"):
                    val = F(x["effects_pp"][measure]["mean"])
                    values.append(point(val))
                    record(dataset,x,label+"_"+frame+"_"+measure,val)
            save("Windows"+short,[label.replace("_"," "),x["tasks"],x["masks"],*values])

    cf = raw["cf_replication"]["primary"]
    for width,z in list(cf["by_width"].items()) + [("All",cf["overall"])]:
        gains = []
        for name in ("actual_minus_removed","inserted_minus_removed"):
            effect = z["effects"][name]
            delta = 100*F(effect["mean"])
            gains.append(point(delta))
            record("Codeforces",z,"width_"+width+"_"+name,delta)
        save("Complete",[width,z["aligned"],z["tasks"],z["masks"],*gains,
                         effect["positive"],effect["tied"],effect["negative"]])

    for group, g in raw["mbpp_control"]["groups"].items():
        m = g["matched"]
        n = dict(tasks=m["problems"], masks=m["masks"])
        for who,text in (("common_member","Remaining voters"),("held_out","Held out")):
            rates=m[who]["rates"]
            changes=[]
            for arm in ("insertion","replacement"):
                val=100*(F(rates[arm])-F(rates["original"]))
                changes.append(point(val))
                record("MBPP",n,group+"_"+who+"_"+arm,val)
            save("Assertions",[group.capitalize(),text,m["problems"],m["masks"],
                               f"{100*float(F(rates['original'])):.2f}",*changes])
    b=raw["mbpp_balance"]
    for group,x in b["groups"].items():
        record("MBPP",b,group+"_error_counts_contribution",100*F(x["contribution"]["held"]))
    for label,z in sorted(raw["count_boundary"]["matched"].items()):
        full=z["all"]
        save("Boundary",[label.replace("_"," "),full["tasks"],full["masks"],
                         full["protected_loss_masks"],full["matched_loss_masks"],
                         z["wider"]["matched_loss_masks"],z["wider"]["masks"]])
    for j,d in raw["livebench"].items():
        counts=list(d["counts"].values())
        save("Overlap",[j,len(counts),sum(v["tasks"] for v in counts),
                        sum(v["joint_livecodebench"] for v in counts),
                        sum(v["excluded"]["nonunique"] for v in counts),
                        sum(v["excluded"]["prior_match"] for v in counts),
                        d["prefix"]["tasks"]+d["full"]["tasks"]])
    buf=io.StringIO()
    writer=csv.writer(buf,lineterminator="\n")
    writer.writerow(("dataset","problems","masks","contrast","unit","value","decimal"))
    writer.writerows(lines)
    tex=""
    for name,table in macros.items():
        tex+="\\newcommand{\\ev"+name+"}{%\n"
        for row in table:
            tex+=" & ".join(map(str,row))+r"\\"+"\n"
        tex+="}\n"
    return {BASE/"evidence_tables.csv":buf.getvalue(), BASE/"evidence_tables.tex":tex}


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    for path,text in build().items():
        if args.check:
            if path.read_bytes()!=text.encode():
                raise ValueError(f"changed file {path.name}")
        else:
            path.write_bytes(text.encode())
