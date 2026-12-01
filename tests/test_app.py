"""app.py 端到端测试(Flask test client):可直接 python3 tests/test_app.py 运行。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web
from core import MAX_SWAPS, swap_out

SAMPLE = {"res_a": "1000000", "res_b": "4000000", "supply": "2000000",
          "budget": "100000", "min_lp": "80000"}


def fresh_client():
    for k in ("pool", "wallet", "quote", "batch", "query", "actual", "error"):
        web.STATE[k] = None
    return web.app.test_client()


def test_index_prefilled():
    c = fresh_client()
    r = c.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    for v in SAMPLE.values():
        assert f'value="{v}"' in html
    # 批量样例预填:同额小单、100 笔、最低到手留空
    assert 'name="sim_in" value="1000"' in html
    assert 'name="sim_count" value="100"' in html
    assert 'name="sim_min_out" value=""' in html


def test_quote_then_reserve_change_then_confirm():
    """试算 -> 他人兑换使储备变化 -> 确认加池按当时储备重算(单笔批量等价旧逻辑)。"""
    c = fresh_client()
    r = c.post("/quote", data=SAMPLE)
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "48,882" in html and "185,882" in html and "97,470" in html  # 试算结果
    assert web.STATE["pool"] == {"res_a": 1_000_000, "res_b": 4_000_000, "supply": 2_000_000}

    r = c.post("/simulate", data={"sim_in": "200000", "sim_count": "1"})
    assert r.status_code == 200
    assert web.STATE["pool"]["res_a"] == 1_200_000
    assert web.STATE["pool"]["res_b"] == 4_000_000 - 664_999

    r = c.post("/confirm")
    html = r.get_data(as_text=True)
    assert "实办成功" in html
    # 按变化后储备重算的方案,而非试算方案
    assert "49,073" in html and "130,646" in html and "81,542" in html
    assert web.STATE["pool"] == {"res_a": 1_299_999, "res_b": 3_335_000, "supply": 2_081_542}


def test_confirm_below_min_lp_refunds_all():
    """达不到最低份额:整笔退回,池储备和总份额照旧。"""
    c = fresh_client()
    data = dict(SAMPLE, min_lp="99999999")
    c.post("/quote", data=data)
    before = dict(web.STATE["pool"])
    r = c.post("/confirm")
    html = r.get_data(as_text=True)
    assert "实办失败" in html and "整笔退回" in html
    assert web.STATE["pool"] == before  # 池子未变


def test_batch_swap_rle_accounting_and_page():
    """百笔同额小单:游程账与逐笔暴力完全一致;同额小单长段被压缩为少量游程。"""
    c = fresh_client()
    c.post("/quote", data=SAMPLE)

    # 情形一:每笔兑出都在变化 —— 游程数等于笔数,账目仍与逐笔一致
    ra0, rb0, a, n = 1_000_000, 4_000_000, 1000, 100
    r = c.post("/simulate", data={"sim_in": str(a), "sim_count": str(n), "sim_min_out": ""})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    batch = web.STATE["batch"]
    ra, rb, total = ra0, rb0, 0
    for _ in range(n):
        o = swap_out(a, ra, rb)
        ra += a
        rb -= o
        total += o
    assert batch["filled"] == n and batch["stopped_at"] is None
    assert web.STATE["pool"]["res_a"] == ra and web.STATE["pool"]["res_b"] == rb
    assert batch["total_in_a"] == n * a and batch["total_out_b"] == total
    assert "游程压缩账" in html and "按笔号查账" in html

    # 情形二:同额小单(每笔 1 A)兑出量长期恒定 —— 1000 笔只压成 1 段
    r = c.post("/simulate", data={"sim_in": "1", "sim_count": "1000"})
    assert r.status_code == 200
    assert len(web.STATE["batch"]["runs"]) == 1
    assert web.STATE["batch"]["runs"][0]["length"] == 1000


def test_million_swap_long_segment_fast_and_compact():
    """10^6 笔长同值段:单段入账,请求快速完成且只留存 1 段。"""
    c = fresh_client()
    c.post("/quote", data=dict(SAMPLE, res_a="1000000000", res_b="4000000000"))
    r = c.post("/simulate", data={"sim_in": "1", "sim_count": str(MAX_SWAPS)})
    assert r.status_code == 200
    batch = web.STATE["batch"]
    assert batch["count"] == MAX_SWAPS and batch["filled"] == MAX_SWAPS
    assert len(batch["runs"]) == 1
    assert web.STATE["pool"]["res_a"] == 10 ** 9 + MAX_SWAPS


def test_min_out_stops_midway_and_remaining_not_charged():
    """中途停单:停单笔与余单显示未成交、不扣 A;页面出现停单提示。"""
    c = fresh_client()
    c.post("/quote", data=SAMPLE)
    a, n = 10_000, 50
    # 先无门槛拿到首笔兑出,门槛设为首笔兑出(第二笔即变小而停)
    c.post("/simulate", data={"sim_in": str(a), "sim_count": str(n)})
    first_run = web.STATE["batch"]["runs"][0]
    first_out = first_run["out"]
    first_ra = first_run["res_a_after"]
    first_rb = first_run["res_b_after"]

    c2 = fresh_client()
    c2.post("/quote", data=SAMPLE)
    r = c2.post("/simulate",
                data={"sim_in": str(a), "sim_count": str(n), "sim_min_out": str(first_out)})
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    batch = web.STATE["batch"]
    assert batch["stopped_at"] == 2 and batch["filled"] == 1
    assert "第 2 笔达不到最低到手" in html and "未成交" in html
    # 只有第一笔扣 A
    assert web.STATE["pool"]["res_a"] == 1_000_000 + a
    # 查停单笔和最后一笔:均未成交,储备停在首笔成交后
    for seq in (2, n):
        rq = c2.post("/query", data={"query_seq": str(seq)})
        assert rq.status_code == 200
        q = web.STATE["query"]
        assert q["filled"] is False and q["out_b"] is None
        assert q["res_a_after"] == 1_000_000 + a
    # 成交笔可查到兑出量与该笔入账后储备
    rq = c2.post("/query", data={"query_seq": "1"})
    q = web.STATE["query"]
    assert q["filled"] and q["out_b"] == first_out
    assert (q["res_a_after"], q["res_b_after"]) == (first_ra, first_rb)


def test_query_ledger_survives_confirm_add_liquidity():
    """加池(成功/失败)后,本批兑换原账仍可按笔号查询。"""
    c = fresh_client()
    c.post("/quote", data=SAMPLE)
    c.post("/simulate", data={"sim_in": "1000", "sim_count": "100"})
    batch_snapshot = web.STATE["batch"]
    c.post("/confirm")  # 样例最低份额 80000,可成功
    assert web.STATE["batch"] == batch_snapshot  # 原账保留
    r = c.post("/query", data={"query_seq": "50"})
    assert r.status_code == 200
    q = web.STATE["query"]
    assert q["filled"] and q["seq"] == 50
    # 原账储备是兑换入账时的快照,不含加池动作
    assert q["res_a_after"] == 1_000_000 + 50 * 1000


def test_validation():
    c = fresh_client()
    assert c.post("/quote", data=dict(SAMPLE, res_a="0")).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, budget="abc")).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, budget=str(10 ** 12 + 1))).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, min_lp="-5")).status_code == 400
    assert c.post("/quote", data=dict(SAMPLE, budget=str(10 ** 12))).status_code == 200

    # 未试算就模拟/查账/确认
    c = fresh_client()
    assert c.post("/simulate", data={"sim_in": "1", "sim_count": "1"}).status_code == 400
    assert c.post("/confirm").status_code == 400
    assert c.post("/query", data={"query_seq": "1"}).status_code == 400

    # 批量参数校验
    c.post("/quote", data=SAMPLE)
    assert c.post("/simulate", data={"sim_in": "0", "sim_count": "1"}).status_code == 400
    assert c.post("/simulate", data={"sim_in": "1", "sim_count": "0"}).status_code == 400
    assert c.post("/simulate",
                  data={"sim_in": "1", "sim_count": str(MAX_SWAPS + 1)}).status_code == 400
    assert c.post("/simulate",
                  data={"sim_in": "1", "sim_count": "1",
                        "sim_min_out": "0"}).status_code == 400
    assert c.post("/simulate",
                  data={"sim_in": "1", "sim_count": str(MAX_SWAPS)}).status_code == 200
    # 笔号越界
    assert c.post("/query", data={"query_seq": str(MAX_SWAPS + 1)}).status_code == 400
    assert c.post("/query", data={"query_seq": "abc"}).status_code == 400
    # 合法笔号(含未成交判定不会越界)
    assert c.post("/query", data={"query_seq": "1"}).status_code == 200


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in fns:
        fn()
        print(f"PASS {fn.__name__}")
    print(f"{len(fns)} tests passed")
