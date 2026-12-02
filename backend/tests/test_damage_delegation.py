"""货损代办授权、核验与签收回执的业务测试。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.seed import SEED_ROWS


class DamageDelegationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db_path = str(Path(self.tmp.name) / "damage.sqlite3")
        os.environ["WORKBENCH_DB"] = db_path
        from app.store import _txn_ctx, store

        _txn_ctx.set(None)
        store.path = Path(db_path)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(store.connect()) as db, db:
            db.execute("DROP TABLE IF EXISTS modules")
            db.execute("CREATE TABLE modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
            db.executemany(
                "INSERT INTO modules VALUES (?,?)",
                [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
            )

        from app.services.damage_delegation import DamageDelegationService
        from app.services.damage_verification import DamageVerificationService
        from app.services.receipt import ReceiptService
        from app.services.settlement import SettlementService

        self.delegations = DamageDelegationService()
        self.verifications = DamageVerificationService()
        self.receipts = ReceiptService()
        self.settlements = SettlementService()

    def tearDown(self):
        from app.store import _txn_ctx

        _txn_ctx.set(None)
        self.tmp.cleanup()

    # ── helpers ─────────────────────────────────────────────────────────

    def delegate(self, waybill="101", owner="甲", inspector="乙", pieces=2):
        entry, missing = self.delegations.create_entry_as(
            {
                "关联运单": waybill,
                "委托人": owner,
                "质检员": inspector,
                "破损件数": pieces,
            },
            actor=owner,
        )
        self.assertEqual(missing, [])
        result, message = self.delegations.run_action_as(entry["id"], "授权代办", actor=owner)
        self.assertIsNotNone(result, message)
        self.assertEqual(result["status"], "生效")
        return result

    def verify(self, waybill, piece, conclusion, actor, submit=True, confirm=False):
        entry, missing = self.verifications.create_entry_as(
            {
                "关联运单": waybill,
                "受损件序号": piece,
                "核验结论": conclusion,
                "证据摘要": f"件{piece}照片",
            },
            actor=actor,
        )
        if submit:
            result, message = self.verifications.run_action_as(entry["id"], "提交凭证", actor=actor)
            self.assertIsNotNone(result, message)
        if confirm:
            result, message = self.verifications.run_action_as(entry["id"], "确认核验", actor=actor)
            self.assertIsNotNone(result, message)
        return self.verifications.get_entry(entry["id"])

    def receipt(self, waybill="101", note="到货时2件破损"):
        entry, missing = self.receipts.create_entry({
            "运单号": waybill,
            "收货人": "丙",
            "签收时间": "2026-12-02 10:00",
            "异常备注": note,
        })
        self.assertEqual(missing, [])
        return entry

    # ── 授权范围 ────────────────────────────────────────────────────────

    def test_delegation_scope_is_per_waybill_and_piece(self):
        delegation = self.delegate("101", pieces=2)

        # 乙不能把委托延伸到运单 102
        record, missing = self.verifications.create_entry_as(
            {"关联运单": "102", "受损件序号": 1, "核验结论": "件1破损"},
            actor="乙",
        )
        self.assertIsNone(record)
        self.assertIn("运单102", missing[0])

        # 也不能超出受权件序号
        record, missing = self.verifications.create_entry_as(
            {"关联运单": "101", "受损件序号": 3, "核验结论": "第3件破损"},
            actor="乙",
        )
        self.assertIsNone(record)
        self.assertIn("第3件", missing[0])

        # 授权范围内可以登记并提交
        record = self.verify("101", 1, "件1外壳破损，内件完好", "乙")
        self.assertEqual(record["委托单号"], delegation["授权编号"])
        self.assertEqual(record["经办归属"], "质检员")

    def test_only_owner_can_authorize_or_revoke(self):
        entry, _ = self.delegations.create_entry_as(
            {"关联运单": "101", "委托人": "甲", "质检员": "乙", "破损件数": 1},
            actor="甲",
        )
        result, message = self.delegations.run_action_as(entry["id"], "授权代办", actor="丙")
        self.assertIsNone(result)
        self.assertIn("委托人", message)

        result, message = self.delegations.create_entry_as(
            {"关联运单": "101", "委托人": "甲", "质检员": "乙", "破损件数": 1},
            actor="丙",
        )
        self.assertIsNone(result)
        self.assertIn("委托人", message[0])

    def test_delegate_cannot_approve_payment(self):
        self.delegate()
        settlement, _ = self.settlements.create_entry(
            {"结算周期": "2026-12", "运单数量": 1, "运费总额": "6000元"}
        )
        result, message = self.settlements.run_action_as(
            settlement["id"], "生成结算", actor="乙"
        )
        self.assertIsNone(result)
        self.assertIn("不能凭随单凭证批准付款", message)
        result, message = self.settlements.run_action_as(
            settlement["id"], "生成结算", actor="甲"
        )
        self.assertIsNotNone(result, message)

    # ── 同一件的最终核验只认一次 ───────────────────────────────────────

    def test_two_inspectors_same_piece_only_one_conclusion(self):
        self.delegate()
        record = self.verify("101", 2, "乙认为受潮", "乙", confirm=False)

        # 委托人接回同一件，可以另行登记，但乙的记录仍是待确认
        owner_record, missing = self.verifications.create_entry_as(
            {"关联运单": "101", "受损件序号": 2, "核验结论": "甲复检正常"}, actor="甲"
        )
        self.assertEqual(missing, [])
        result, message = self.verifications.run_action_as(
            owner_record["id"], "确认核验", actor="甲"
        )
        self.assertIsNotNone(result, message)

        # 乙的记录被保留为证据但不再产生结论
        stored = self.verifications.get_entry(record["id"])
        self.assertEqual(stored["status"], "已失效")
        self.assertIn("委托人甲", stored["无效原因"])
        self.assertEqual(stored["证据摘要"], "件2照片")

        # 乙不能对已失效的原请求另开一份结论
        result, message = self.verifications.run_action_as(
            record["id"], "确认核验", actor="乙"
        )
        self.assertIsNone(result)

        # 甲也不能再对同一件产生第二份最终结论
        result, message = self.verifications.run_action_as(
            owner_record["id"], "确认核验", actor="甲"
        )
        self.assertIsNotNone(result)
        self.assertIn("不重复计", message)

    def test_same_piece_second_confirmation_is_rejected(self):
        self.delegate()
        first = self.verify("101", 1, "乙确认破损", "乙", confirm=True)
        second, _ = self.verifications.create_entry_as(
            {"关联运单": "101", "受损件序号": 1, "核验结论": "甲另行确认"}, actor="甲"
        )
        result, message = self.verifications.run_action_as(
            second["id"], "确认核验", actor="甲"
        )
        self.assertIsNone(result)
        self.assertIn("只认一份结论", message)
        self.assertEqual(
            self.verifications.get_entry(first["id"])["status"], "已确认"
        )

    # ── 收回授权 ────────────────────────────────────────────────────────

    def test_revocation_freezes_pending_but_keeps_evidence(self):
        delegation = self.delegate()
        submitted = self.verify("101", 2, "件2受潮", "乙", confirm=False)

        result, message = self.delegations.run_action_as(
            delegation["id"], "收回授权", actor="甲"
        )
        self.assertIsNotNone(result, message)

        frozen = self.verifications.get_entry(submitted["id"])
        self.assertEqual(frozen["status"], "已失效")
        self.assertEqual(frozen["证据摘要"], "件2照片")
        self.assertIn("保留可查", frozen["无效原因"])

        result, message = self.verifications.run_action_as(
            submitted["id"], "确认核验", actor="乙"
        )
        self.assertIsNone(result)
        self.assertIn("已失效", message)

        # 乙不能重新开一份，甲接回后可以核验
        record, missing = self.verifications.create_entry_as(
            {"关联运单": "101", "受损件序号": 2, "核验结论": "乙再试"}, actor="乙"
        )
        self.assertIsNone(record)
        self.assertIn("没有生效的代办授权", missing[0])

        self.verify("101", 2, "甲复检：仅外箱受潮", "甲", confirm=True)

    def test_revocation_and_delegate_submission_race_is_serialised(self):
        """收回与提交并发时，两种提交顺序都不能绕过授权。"""
        # 顺序一：先收回，再提交
        delegation = self.delegate()
        draft, _ = self.verifications.create_entry_as(
            {"关联运单": "101", "受损件序号": 1, "核验结论": "件1破损"}, actor="乙"
        )
        self.delegations.run_action_as(delegation["id"], "收回授权", actor="甲")
        result, message = self.verifications.run_action_as(
            draft["id"], "提交凭证", actor="乙"
        )
        self.assertIsNone(result)

        # 顺序二：先提交，再收回；已受理的凭证保留可查但不产生结论
        second = self.delegate("101", pieces=2)
        submitted = self.verify("101", 2, "件2受潮", "乙", confirm=False)
        self.delegations.run_action_as(second["id"], "收回授权", actor="甲")
        self.assertEqual(
            self.verifications.get_entry(submitted["id"])["status"], "已失效"
        )
        result, _ = self.verifications.run_action_as(
            submitted["id"], "确认核验", actor="乙"
        )
        self.assertIsNone(result)

    def test_accepted_record_survives_revocation(self):
        delegation = self.delegate()
        accepted = self.verify("101", 1, "件1破损", "乙", confirm=True)
        self.delegations.run_action_as(delegation["id"], "收回授权", actor="甲")

        stored = self.verifications.get_entry(accepted["id"])
        self.assertEqual(stored["status"], "已确认")
        self.assertTrue(stored["最终结论"])
        summary = self.receipts.damage_receipt(self.receipt()["id"])
        adopted = {item["受损件序号"]: item for item in summary["结论采纳"]}
        self.assertEqual(adopted[1]["受理编号"], accepted["受理编号"])
        self.assertEqual(adopted[1]["经办归属"], "质检员")

    def test_receipt_blocks_closure_until_all_pieces_concluded(self):
        self.delegate()
        self.verify("101", 1, "件1破损", "乙", confirm=True)
        receipt = self.receipt(note="2件破损")

        result, message = self.receipts.run_action_as(
            receipt["id"], "确认签收", actor="丙"
        )
        self.assertIsNone(result)
        self.assertIn("1件未形成有效结论", message)

        summary = self.receipts.damage_receipt(receipt["id"])
        self.assertEqual(summary["需要核验件"], [1, 2])
        self.assertEqual(summary["未形成有效结论件"], [2])
        self.assertFalse(summary["允许结案"])

        self.verify("101", 2, "件2受潮", "甲", confirm=True)
        summary = self.receipts.damage_receipt(receipt["id"])
        self.assertEqual(summary["未形成有效结论件数"], 0)
        self.assertTrue(summary["允许结案"])

        result, message = self.receipts.run_action_as(
            receipt["id"], "确认签收", actor="丙"
        )
        self.assertIsNotNone(result, message)
        self.assertEqual(result["status"], "已确认")

    def test_note_without_damage_closes_without_delegation(self):
        receipt = self.receipt(note="收货及时，无破损")
        summary = self.receipts.damage_receipt(receipt["id"])
        self.assertFalse(summary["备注判定"]["涉及货损"])
        self.assertEqual(summary["需要核验件"], [])
        result, message = self.receipts.run_action_as(
            receipt["id"], "确认签收", actor="丙"
        )
        self.assertIsNotNone(result, message)

    def test_closure_adopts_owner_conclusion_over_delegate(self):
        delegation = self.delegate()
        submitted = self.verify("101", 2, "乙认为受潮", "乙", confirm=False)
        self.delegations.run_action_as(delegation["id"], "收回授权", actor="甲")
        self.verify("101", 1, "件1复检", "甲", confirm=True)
        owner = self.verify("101", 2, "甲复检正常", "甲", confirm=True)

        receipt = self.receipt(note="2件破损")
        result, message = self.receipts.run_action_as(
            receipt["id"], "确认签收", actor="丙"
        )
        self.assertIsNotNone(result, message)
        adopted = {
            item["受损件序号"]: item
            for item in result["货损代办回执"]["结论采纳"]
        }
        self.assertEqual(adopted[2]["受理编号"], owner["受理编号"])
        self.assertEqual(adopted[2]["确认归属"], "委托人")
        not_adopted = {item["受损件序号"]: item for item in result["货损代办回执"]["未采用结论"]}
        self.assertEqual(not_adopted[2]["受理编号"], submitted["受理编号"])
        self.assertEqual(not_adopted[2]["质检员"], "乙")

    # ── 历史可区分甲和乙 ───────────────────────────────────────────────

    def test_history_distinguishes_owner_and_inspector(self):
        from app.services import damage_audit

        delegation = self.delegate()
        self.verify("101", 1, "件1破损", "乙", confirm=True)
        submitted = self.verify("101", 2, "件2受潮", "乙", confirm=False)
        self.delegations.run_action_as(delegation["id"], "收回授权", actor="甲")
        self.verify("101", 2, "甲复检正常", "甲", confirm=True)

        rows = damage_audit.history("101")
        roles = {(row["经办人"], row["角色"]) for row in rows}
        self.assertIn(("甲", "委托人"), roles)
        self.assertIn(("乙", "质检员"), roles)
        actions = {(row["经办人"], row["动作"]) for row in rows}
        self.assertIn(("乙", "提交凭证"), actions)
        self.assertIn(("甲", "收回授权"), actions)
        self.assertIn(("甲", "确认核验"), actions)
        # 乙后来提交的原请求仍是乙的动作，没有被改写成甲
        self.assertTrue(
            all(
                row["经办人"] == "乙"
                for row in rows
                if row["记录编号"] == submitted["id"] and row["动作"] == "提交凭证"
            )
        )


if __name__ == "__main__":
    unittest.main()
