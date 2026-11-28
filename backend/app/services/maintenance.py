"""船舶维保领域服务：关联船舶，并对接租船维保授权凭证。

机务在维保点安排维保（动作「安排维保」）时：
- 承租方（租方）只能凭有效的租船维保授权凭证签发「小修」；凭证失效、
  超出租期、作业类别超出授权范围（如大修）一律拦截并在记录里留痕；
- 船东可直接安排小修；大修属于重大维保，先转「待船东确认」，再由
  「船东确认」动作放行；
- 同一维保点、同一计划时段不允许两笔作业重叠；
- 签发时把凭证编号、授权范围、签发人、责任承担方快照写入记录，
  凭证之后终止/撤销不改变已经批准作业的历史信息。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.charter_auth import CharterAuthService
from app.store import store

_SLOT_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})\s*[-~—]\s*(\d{1,2}:\d{2})")
# 动作里可能出现的作业类别关键字
_KIND_KEYWORDS = ("大修", "小修")


def _parse_slot(slot: str) -> tuple[date, datetime, datetime] | None:
    """解析「2026-11-28 14:00-16:00」格式的计划时段。"""
    match = _SLOT_RE.search(str(slot or ""))
    if not match:
        return None
    day, start_text, end_text = match.groups()
    try:
        day_value = date.fromisoformat(day)
        start = datetime.combine(day_value, datetime.strptime(start_text, "%H:%M").time())
        end = datetime.combine(day_value, datetime.strptime(end_text, "%H:%M").time())
    except ValueError:
        return None
    if end <= start:
        return None
    return day_value, start, end


class MaintenanceService(BaseModuleService):
    MODULE = "maintenance"
    ENTITY = "维保记录"
    OPERATION_TERM = "安排维保"
    LIST_FIELDS = [
        "维保项目", "维保周期", "作业类别", "维保点", "计划时段", "上次维保日",
        "下次到期", "责任承担方", "签发方", "签发人", "签发时间",
        "授权凭证编号", "授权范围", "凭证校验结果", "登记编号",
        "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["维保项目", "维保周期"]
    STATUS_ORDER = ["草稿", "待确认", "待船东确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "安排维保": "已确认",          # 目标状态在 run_action 内按场景覆盖
        "提交确认": "待确认",
        "船东确认": "已确认",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["vessel_id", "charter_auth_id"]

    def run_action(
        self,
        entry_id: int,
        action: str,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        context = context or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "撤回记录":
            entry["status"] = target
            entry["pending"] = False
            return entry, "维保记录已撤回"

        if action == "提交确认":
            entry["status"] = target
            entry["pending"] = True
            return entry, "维保记录已提交确认"

        if action == "船东确认":
            if entry.get("status") != "待船东确认":
                return None, "只有处于「待船东确认」的重大维保才能执行船东确认"
            self._stamp(
                entry,
                issuer_side="船东",
                issuer=str(context.get("issuer") or entry.get("负责人") or "船东机务"),
                credential=None,
                check_note="重大维保（大修）已经船东确认，由船东承担",
            )
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = False
            return entry, "重大维保已经船东确认放行"

        if action == "安排维保":
            if entry.get("status") in ("已确认", "已撤回"):
                return None, f"维保记录已{entry.get('status')}，不能重复安排"
            missing = [
                field for field in ("作业类别", "维保点", "计划时段")
                if not str(entry.get(field) or "").strip()
            ]
            if missing:
                return None, f"安排维保前必须补齐排期信息：{'、'.join(missing)}"
            if _parse_slot(str(entry.get("计划时段"))) is None:
                return None, (
                    "计划时段格式无法识别，应为「YYYY-MM-DD HH:MM-HH:MM」，"
                    f"当前为：{entry.get('计划时段')}"
                )
            return self._arrange(entry, context)

        return None, f"动作「{action}」缺少处理逻辑"

    # ── 安排维保：排期冲突 + 授权凭证校验 ──

    def _arrange(
        self,
        entry: dict[str, Any],
        context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        vessel_id = entry.get("vessel_id")
        work_kind = str(entry.get("作业类别") or "").strip()
        if work_kind not in _KIND_KEYWORDS:
            return None, "作业类别必须是「小修」或「大修」，无法安排维保"

        conflict = self._slot_conflict(entry)
        if conflict is not None:
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["abnormal"] = True
            entry["凭证校验结果"] = (
                f"时段冲突拦截：维保点「{entry.get('维保点')}」的{entry.get('计划时段')}"
                f"与维保记录{conflict.get('id')}（{conflict.get('维保项目')}，"
                f"{conflict.get('计划时段')}）重叠"
            )
            return None, (
                f"安排被拦截：{entry.get('维保点')} {entry.get('计划时段')} "
                f"与已排维保记录{conflict.get('id')}时段冲突"
            )

        issuer_side = str(context.get("issuer_side") or "船东").strip()
        issuer = str(
            context.get("issuer") or entry.get("负责人") or "机务值班员"
        ).strip()

        if issuer_side == "租方":
            return self._arrange_by_charter(entry, issuer, context)
        return self._arrange_by_owner(entry, issuer)

    def _arrange_by_charter(
        self,
        entry: dict[str, Any],
        issuer: str,
        context: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        auth_id = context.get("charter_auth_id", entry.get("charter_auth_id"))
        credential, reason = CharterAuthService().authorize_maintenance(
            auth_id, entry.get("vessel_id"), str(entry.get("作业类别")),
        )
        if credential is None:
            # 越权/租期外/无凭证：拦截并留痕，记录保持草稿待处理
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["abnormal"] = True
            entry["签发方"] = "租方"
            entry["签发人"] = issuer
            entry["凭证校验结果"] = f"拦截：{reason}"
            return None, f"机务拦截租方申请：{reason}"

        self._stamp(
            entry,
            issuer_side="租方",
            issuer=issuer,
            credential=credential,
            check_note=reason,
        )
        entry["charter_auth_id"] = int(credential["id"])
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, (
            f"租方代办小修已凭凭证{credential.get('凭证编号')}签发"
            f"（{entry.get('维保点')} {entry.get('计划时段')}）"
        )

    def _arrange_by_owner(
        self,
        entry: dict[str, Any],
        issuer: str,
    ) -> tuple[dict[str, Any] | None, str]:
        if entry.get("作业类别") == "大修":
            # 重大维保仍需船东确认：先挂起，不直接签发
            self._stamp(
                entry,
                issuer_side="船东",
                issuer=issuer,
                credential=None,
                check_note="大修属重大维保，须船东确认后方可执行",
            )
            entry["status"] = "待船东确认"
            entry["pending"] = True
            entry["abnormal"] = False
            return entry, "大修已登记，转入待船东确认"

        self._stamp(
            entry,
            issuer_side="船东",
            issuer=issuer,
            credential=None,
            check_note="船东自行安排小修，无需租船维保授权凭证",
        )
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, f"船东小修已签发（{entry.get('维保点')} {entry.get('计划时段')}）"

    def _stamp(
        self,
        entry: dict[str, Any],
        *,
        issuer_side: str,
        issuer: str,
        credential: dict[str, Any] | None,
        check_note: str,
    ) -> None:
        """写入签发快照：凭证后续终止/撤销不修改这里的历史信息。"""
        entry["签发方"] = issuer_side
        entry["签发人"] = issuer
        entry["签发时间"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        entry["凭证校验结果"] = check_note
        if credential is not None:
            entry["charter_auth_id"] = int(credential["id"])
            entry["授权凭证编号"] = credential.get("凭证编号")
            entry["授权范围"] = credential.get("授权作业类别")
            entry["责任承担方"] = "承租方（代办小修）"
        else:
            entry["责任承担方"] = "船东（%s）" % entry.get("作业类别", "维保")

    def _slot_conflict(
        self,
        entry: dict[str, Any],
    ) -> dict[str, Any] | None:
        parsed = _parse_slot(str(entry.get("计划时段") or ""))
        if parsed is None:
            return None  # 时段格式不规范时不参与冲突计算，由必填/人工核对兜底
        _, start, end = parsed
        point = str(entry.get("维保点") or "").strip()
        for row in store.rows(self.MODULE):
            if row.get("id") == entry.get("id"):
                continue
            if row.get("status") == "已撤回":
                continue
            if str(row.get("维保点") or "").strip() != point:
                continue
            other = _parse_slot(str(row.get("计划时段") or ""))
            if other is None:
                continue
            _, other_start, other_end = other
            if start < other_end and other_start < end:
                return row
        return None
