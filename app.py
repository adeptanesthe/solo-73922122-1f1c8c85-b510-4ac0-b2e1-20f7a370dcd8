"""Flask 离线网页:钱包只有 A 币,向 A/B 恒定乘积池加流动性。

流程:
1. 录入两币储备、LP 总份额、A 预算、最低可接受份额(均为正整数,预算 <= 10^12)-> 试算。
2. 试算后可模拟另一钱包在同池用 A 换 B(会改变当前池储备)。
3. 确认加池:按当时储备重算最优方案;铸成份额 < 最低可接受份额则整笔退回,
   池储备和总份额照旧。
"""
from flask import Flask, render_template, request

from core import MAX_BUDGET, plan_add_liquidity, swap_out

app = Flask(__name__)

# ---- 预填样例(可直接操作) ----
SAMPLE = {
    "res_a": 1_000_000,
    "res_b": 4_000_000,
    "supply": 2_000_000,
    "budget": 100_000,
    "min_lp": 80_000,
    "sim_in": 200_000,
}

# ---- 服务端内存状态(离线演示,单进程) ----
# pool: 当前池子状态(模拟兑换/成功加池都会改变它)
# wallet: 最近一次试算的钱包参数(确认加池时沿用)
# quote / sim / actual: 各步骤结果,用于页面展示
STATE = {
    "pool": None,      # {"res_a","res_b","supply"}
    "wallet": None,    # {"budget","min_lp"}
    "quote": None,     # 试算结果(含计算时储备)
    "sim": None,       # 最近一次模拟兑换结果
    "actual": None,    # 确认加池(实办)结果
    "error": None,     # 校验错误信息
}


def parse_positive_int(raw, label, max_value=None):
    """把表单字符串解析为正整数,失败抛出 ValueError。"""
    s = (raw or "").strip()
    if not s or not (s.isascii() and s.isdigit()):
        raise ValueError(f"{label}必须是正整数")
    v = int(s)
    if v <= 0:
        raise ValueError(f"{label}必须是正整数")
    if max_value is not None and v > max_value:
        raise ValueError(f"{label}不能超过 {max_value}")
    return v


def render(**extra):
    ctx = {
        "sample": SAMPLE,
        "pool": STATE["pool"],
        "wallet": STATE["wallet"],
        "quote": STATE["quote"],
        "sim": STATE["sim"],
        "actual": STATE["actual"],
        "error": STATE["error"],
        # 表单回显:优先当前池状态,否则样例
        "form": extra.pop("form", None) or dict(
            res_a=STATE["pool"]["res_a"] if STATE["pool"] else SAMPLE["res_a"],
            res_b=STATE["pool"]["res_b"] if STATE["pool"] else SAMPLE["res_b"],
            supply=STATE["pool"]["supply"] if STATE["pool"] else SAMPLE["supply"],
            budget=STATE["wallet"]["budget"] if STATE["wallet"] else SAMPLE["budget"],
            min_lp=STATE["wallet"]["min_lp"] if STATE["wallet"] else SAMPLE["min_lp"],
            sim_in=SAMPLE["sim_in"],
        ),
    }
    ctx.update(extra)
    return render_template("index.html", **ctx)


@app.get("/")
def index():
    STATE["error"] = None
    return render()


@app.post("/quote")
def quote():
    """试算:以表单录入的储备/总份额重置池子,并给出最优加池方案(不改变池子)。"""
    STATE["error"] = None
    try:
        res_a = parse_positive_int(request.form.get("res_a"), "A 储备")
        res_b = parse_positive_int(request.form.get("res_b"), "B 储备")
        supply = parse_positive_int(request.form.get("supply"), "LP 总份额")
        budget = parse_positive_int(request.form.get("budget"), "A 预算", MAX_BUDGET)
        min_lp = parse_positive_int(request.form.get("min_lp"), "最低可接受份额")
    except ValueError as e:
        STATE["error"] = str(e)
        return render(form=request.form.to_dict()), 400

    STATE["pool"] = {"res_a": res_a, "res_b": res_b, "supply": supply}
    STATE["wallet"] = {"budget": budget, "min_lp": min_lp}
    STATE["sim"] = None
    STATE["actual"] = None

    plan = plan_add_liquidity(res_a, res_b, supply, budget)
    STATE["quote"] = {
        "at": dict(STATE["pool"]),   # 计算时储备
        "plan": plan.as_dict(),
        "ok": plan.minted >= min_lp,
        "min_lp": min_lp,
        "budget": budget,
    }
    return render()


@app.post("/simulate")
def simulate():
    """模拟另一钱包在当前池用 A 换 B(改变当前池储备,不影响已展示的试算结果)。"""
    STATE["error"] = None
    if STATE["pool"] is None:
        STATE["error"] = "请先试算以建立池子"
        return render(), 400
    try:
        amount_in = parse_positive_int(request.form.get("sim_in"), "模拟兑换的 A 数量")
    except ValueError as e:
        STATE["error"] = str(e)
        return render(), 400

    pool = STATE["pool"]
    out = swap_out(amount_in, pool["res_a"], pool["res_b"])
    before = dict(pool)
    pool["res_a"] += amount_in          # 付出的 A 全额入池
    pool["res_b"] -= out
    STATE["sim"] = {"in_a": amount_in, "out_b": out, "before": before, "after": dict(pool)}
    STATE["actual"] = None              # 储备变了,之前的实办结果不再适用
    return render()


@app.post("/confirm")
def confirm():
    """确认加池:按当时储备重算;达不到最低份额则整笔退回,池储备和总份额照旧。"""
    STATE["error"] = None
    if STATE["pool"] is None or STATE["wallet"] is None:
        STATE["error"] = "请先试算"
        return render(), 400

    pool = STATE["pool"]
    budget = STATE["wallet"]["budget"]
    min_lp = STATE["wallet"]["min_lp"]
    at = dict(pool)  # 实办时储备

    plan = plan_add_liquidity(pool["res_a"], pool["res_b"], pool["supply"], budget)
    if plan.minted < min_lp:
        # 整笔退回:池储备和总份额照旧
        STATE["actual"] = {
            "at": at, "success": False, "min_lp": min_lp, "budget": budget,
            "plan": plan.as_dict(),
            "refund_a": budget, "refund_b": 0,
            "pool": dict(pool),
        }
    else:
        pool["res_a"] = plan.res_a_after
        pool["res_b"] = plan.res_b_after
        pool["supply"] = plan.supply_after
        STATE["actual"] = {
            "at": at, "success": True, "min_lp": min_lp, "budget": budget,
            "plan": plan.as_dict(),
            "refund_a": plan.refund_a, "refund_b": plan.refund_b,
            "pool": dict(pool),
        }
    return render()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000)
