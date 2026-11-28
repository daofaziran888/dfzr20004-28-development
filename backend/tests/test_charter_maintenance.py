"""临时租船维保授权场景测试。

业务故事：
- 船东向承租方签发租船维保授权凭证（仅授权小修，大修归船东）；
- 机务在维保点安排 14:00 的一笔租方代办小修和一笔船东大修；
- 承租方先提交在途小修，随后船舶提前交还船东；
- 船东又预约同一机务窗口，两笔作业时段冲突；
- 核对在途小修、越权大修、租期外新申请各自拿到的凭证结果；
- 已批准作业保留当时的签发人与授权范围快照；重大维保仍需船东确认。
"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create(module: str, fields: dict) -> dict:
    resp = client.post(f"/api/{module}", json={"values": fields})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["ok"], data.get("message")
    return data["entry"]


def _action(module: str, entry_id: int, action: str, context: dict | None = None) -> dict:
    resp = client.post(
        f"/api/{module}/{entry_id}/actions",
        json={"action": action, "context": context or {}},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _get(module: str, entry_id: int) -> dict:
    resp = client.get(f"/api/{module}/{entry_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _make_credential(vessel_id: int, *, start: str, end: str) -> dict:
    unique = uuid.uuid4().hex[:8]
    return _create("charter_auth", {
        "凭证编号": f"CMA-TEST-{unique}",
        "vessel_id": vessel_id,
        "船名": "授权场景测试船",
        "承租方": "测试承租方有限公司",
        "租期开始": start,
        "租期结束": end,
        "授权作业类别": "小修",
        "签发人": "船东机务老赵",
    })


def _make_maintenance(vessel_id: int, kind: str, point: str, slot: str, item: str) -> dict:
    return _create("maintenance", {
        "维保项目": item,
        "维保周期": "6个月",
        "作业类别": kind,
        "维保点": point,
        "计划时段": slot,
        "vessel_id": vessel_id,
    })


def test_full_charter_maintenance_scenario():
    # 准备一条专用船舶和一张当前租期内、仅授权小修的凭证
    vessel = _create("vessel", {
        "船名": "租船维保场景船", "船舶类型": "散货船", "载重吨位": "5000吨",
    })
    vessel_id = vessel["id"]
    credential = _make_credential(vessel_id, start="2026-10-01", end="2026-12-31")
    auth_id = credential["id"]
    issued = _action("charter_auth", auth_id, "签发授权")
    assert issued["ok"]
    assert _get("charter_auth", auth_id)["status"] == "生效中"

    point = f"场景维保点-{uuid.uuid4().hex[:6]}"
    slot = "2026-11-28 14:00-16:00"

    # ── 1. 承租方先提交 14:00 的代办小修（在途小修）──
    minor = _make_maintenance(vessel_id, "小修", point, slot, "舷阀密封件更换")
    ok = _action("maintenance", minor["id"], "安排维保", {
        "issuer_side": "租方", "issuer": "承租方机务小钱", "charter_auth_id": auth_id,
    })
    assert ok["ok"], ok["message"]
    minor_after = _get("maintenance", minor["id"])
    assert minor_after["status"] == "已确认"
    assert minor_after["责任承担方"] == "承租方（代办小修）"
    assert minor_after["授权凭证编号"] == credential["凭证编号"]
    assert minor_after["授权范围"] == "小修"
    assert minor_after["签发方"] == "租方"
    assert minor_after["签发人"] == "承租方机务小钱"
    assert minor_after["charter_auth_id"] == auth_id
    assert "校验通过" in minor_after["凭证校验结果"]

    # ── 2. 承租方拿同一张凭证申请大修：越权，必须拦截 ──
    overreach = _make_maintenance(
        vessel_id, "大修", f"{point}-坞", "2026-11-29 09:00-12:00", "主机曲轴大修",
    )
    blocked = _action("maintenance", overreach["id"], "安排维保", {
        "issuer_side": "租方", "issuer": "承租方机务小钱", "charter_auth_id": auth_id,
    })
    assert not blocked["ok"]
    assert "越权" in blocked["message"]
    overreach_after = _get("maintenance", overreach["id"])
    assert overreach_after["abnormal"] is True
    assert overreach_after["status"] != "已确认"
    assert "拦截" in overreach_after["凭证校验结果"]

    # ── 3. 船提前交还船东：凭证终止，承租方不能再签发新作业 ──
    returned = _action("charter_auth", auth_id, "提前还船")
    assert returned["ok"]
    auth_after = _get("charter_auth", auth_id)
    assert auth_after["status"] == "已终止"
    assert auth_after["交船状态"] == "提前还船"

    after_return = _make_maintenance(
        vessel_id, "小修", f"{point}-2", "2026-11-30 09:00-11:00", "管路法兰紧固",
    )
    blocked_expired = _action("maintenance", after_return["id"], "安排维保", {
        "issuer_side": "租方", "issuer": "承租方机务小钱", "charter_auth_id": auth_id,
    })
    assert not blocked_expired["ok"]
    assert "租期" in blocked_expired["message"]
    assert _get("maintenance", after_return["id"])["abnormal"] is True

    # ── 4. 已批准的在途小修保留当时签发快照，不受凭证终止影响 ──
    minor_snapshot = _get("maintenance", minor["id"])
    assert minor_snapshot["status"] == "已确认"
    assert minor_snapshot["签发人"] == "承租方机务小钱"
    assert minor_snapshot["授权范围"] == "小修"
    assert minor_snapshot["授权凭证编号"] == credential["凭证编号"]
    assert minor_snapshot["责任承担方"] == "承租方（代办小修）"

    # ── 5. 船东预约同一个 14:00 机务窗口：时段冲突拦截 ──
    owner_overlap = _make_maintenance(
        vessel_id, "小修", point, "2026-11-28 15:00-17:00", "船东补做管路检查",
    )
    conflict = _action("maintenance", owner_overlap["id"], "安排维保", {
        "issuer_side": "船东", "issuer": "船东机务老赵",
    })
    assert not conflict["ok"]
    assert "时段冲突" in conflict["message"]
    overlap_after = _get("maintenance", owner_overlap["id"])
    assert overlap_after["abnormal"] is True
    assert "时段冲突拦截" in overlap_after["凭证校验结果"]

    # 换一个不冲突的窗口，船东小修可以正常签发
    owner_minor = _make_maintenance(
        vessel_id, "小修", point, "2026-11-28 17:30-19:00", "船东小修例行检查",
    )
    owner_ok = _action("maintenance", owner_minor["id"], "安排维保", {
        "issuer_side": "船东", "issuer": "船东机务老赵",
    })
    assert owner_ok["ok"], owner_ok["message"]
    owner_minor_after = _get("maintenance", owner_minor["id"])
    assert owner_minor_after["status"] == "已确认"
    assert owner_minor_after["责任承担方"].startswith("船东")

    # ── 6. 船东的大修属重大维保：先待确认，再经船东确认放行 ──
    major = _make_maintenance(
        vessel_id, "大修", f"{point}-坞", "2026-12-02 09:00-17:00", "尾轴轴封大修",
    )
    pending = _action("maintenance", major["id"], "安排维保", {
        "issuer_side": "船东", "issuer": "船东机务老赵",
    })
    assert pending["ok"]
    major_after = _get("maintenance", major["id"])
    assert major_after["status"] == "待船东确认"
    # 未确认前不能直接当作已批准
    assert major_after["责任承担方"].startswith("船东")

    confirm = _action("maintenance", major["id"], "船东确认", {"issuer": "船东代表孙总"})
    assert confirm["ok"]
    confirmed = _get("maintenance", major["id"])
    assert confirmed["status"] == "已确认"
    assert confirmed["签发人"] == "船东代表孙总"
    assert "船东确认" in confirmed["凭证校验结果"]


def test_charter_credential_outside_term_window():
    """凭证日期区间本身不覆盖当前日期时，租方新申请按租期外拦截。"""
    vessel = _create("vessel", {
        "船名": "租期外场景船", "船舶类型": "散货船", "载重吨位": "3000吨",
    })
    # 租期完全落在过去
    credential = _make_credential(vessel["id"], start="2026-01-01", end="2026-02-28")
    _action("charter_auth", credential["id"], "签发授权")

    point = f"过期维保点-{uuid.uuid4().hex[:6]}"
    record = _make_maintenance(
        vessel["id"], "小修", point, "2026-11-28 14:00-15:00", "租期外小修申请",
    )
    result = _action("maintenance", record["id"], "安排维保", {
        "issuer_side": "租方", "issuer": "租方机务", "charter_auth_id": credential["id"],
    })
    assert not result["ok"]
    assert "租期" in result["message"]
    assert _get("maintenance", record["id"])["abnormal"] is True


def test_credential_must_match_vessel():
    """凭证关联 A 船，不能用于给 B 船签发维保。"""
    vessel_a = _create("vessel", {
        "船名": "凭证所属船A", "船舶类型": "散货船", "载重吨位": "2000吨",
    })
    vessel_b = _create("vessel", {
        "船名": "申请作业船B", "船舶类型": "散货船", "载重吨位": "2000吨",
    })
    credential = _make_credential(vessel_a["id"], start="2026-10-01", end="2026-12-31")
    _action("charter_auth", credential["id"], "签发授权")

    point = f"跨船维保点-{uuid.uuid4().hex[:6]}"
    record = _make_maintenance(
        vessel_b["id"], "小修", point, "2026-11-28 14:00-15:00", "跨船小修申请",
    )
    result = _action("maintenance", record["id"], "安排维保", {
        "issuer_side": "租方", "issuer": "租方机务", "charter_auth_id": credential["id"],
    })
    assert not result["ok"]
    assert "不属于本船" in result["message"]


def test_terminated_credential_cannot_be_reused_and_authorization_trace():
    """已终止凭证不能再执行动作；pipeline 追溯能拿到签发快照与凭证当前状态。"""
    vessel = _create("vessel", {
        "船名": "追溯场景船", "船舶类型": "散货船", "载重吨位": "4000吨",
    })
    credential = _make_credential(vessel["id"], start="2026-10-01", end="2026-12-31")
    _action("charter_auth", credential["id"], "签发授权")

    point = f"追溯维保点-{uuid.uuid4().hex[:6]}"
    record = _make_maintenance(
        vessel["id"], "小修", point, "2026-11-28 14:00-15:30", "追溯用小修",
    )
    _action("maintenance", record["id"], "安排维保", {
        "issuer_side": "租方", "issuer": "租方机务小周", "charter_auth_id": credential["id"],
    })
    _action("charter_auth", credential["id"], "提前还船")

    # 已终止凭证上再动作会被拒绝
    again = _action("charter_auth", credential["id"], "撤销授权")
    assert not again["ok"]

    resp = client.get(f"/api/pipeline/maintenance/{record['id']}/authorization")
    assert resp.status_code == 200
    trace = resp.json()
    assert trace["found"]
    assert trace["record"]["snapshot_credential_no"] == credential["凭证编号"]
    assert trace["record"]["snapshot_scope"] == "小修"
    assert trace["record"]["issuer"] == "租方机务小周"
    assert trace["credential"]["status"] == "已终止"
    assert trace["credential_still_active"] is False


def test_missing_credential_blocks_charter_application():
    """租方不提供凭证时，机务直接拦截。"""
    vessel = _create("vessel", {
        "船名": "无凭证场景船", "船舶类型": "散货船", "载重吨位": "3000吨",
    })
    point = f"无证维保点-{uuid.uuid4().hex[:6]}"
    record = _make_maintenance(
        vessel["id"], "小修", point, "2026-11-28 14:00-15:00", "无凭证小修",
    )
    result = _action("maintenance", record["id"], "安排维保", {
        "issuer_side": "租方", "issuer": "租方机务",
    })
    assert not result["ok"]
    assert "授权凭证" in result["message"]
    assert _get("maintenance", record["id"])["abnormal"] is True
