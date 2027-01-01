"""Regression tests for developer-only publish-claim reconciliation callbacks."""
import ast
import html
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


def _load_handler():
    source = Path("handlers/handlers_callback.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef)
        and node.name == "CallbackHandlers"
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_handle_publish_claim_admin_action"
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)

    class Config:
        allowed = True

        @classmethod
        def is_developer(cls, user_id):
            return cls.allowed and user_id == 7

    class Button:
        def __init__(self, text, callback_data):
            self.text = text
            self.callback_data = callback_data

    class Markup:
        def __init__(self, inline_keyboard):
            self.inline_keyboard = inline_keyboard

    async def trans(key, lang, fallback):
        return fallback

    namespace = {
        "CONFIG": Config,
        "safe_edit": AsyncMock(),
        "_trans": trans,
        "DB": SimpleNamespace(),
        "_row_to_dict": lambda row: dict(row) if row else {},
        "_coerce_int": lambda value, default=0: (
            int(value) if value is not None else default
        ),
        "_html": html,
        "_safe_display_name": lambda value, fallback, limit, escape=True: (
            html.escape(str(value or fallback)[:limit])
            if escape else str(value or fallback)[:limit]
        ),
        "_safe_str": lambda value, fallback="": str(value or fallback),
        "InlineKeyboardButton": Button,
        "InlineKeyboardMarkup": Markup,
        "KeyboardFactory": SimpleNamespace(
            get_text=lambda key, lang: "رجوع"
        ),
        "CB": SimpleNamespace(ADMIN_CHANNELS="admin_channels"),
        "logger": logging.getLogger(__name__),
    }
    exec(compile(isolated, "handlers/handlers_callback.py", "exec"), namespace)
    return namespace[" _handle_publish_claim_admin_action".strip()], namespace


class PublishClaimAdminReconciliationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.handler, self.ns = _load_handler()
        self.query = SimpleNamespace(data="", message=None)
        self.context = SimpleNamespace(bot=object())
        self.db = self.ns["DB"]
        self.db.fetchval = AsyncMock(return_value=0)

    async def invoke(self, data, user_id=7):
        self.query.data = data
        return await self.handler(
            None, self.context, self.query, user_id, "ar", data
        )

    async def test_unauthorized_user_cannot_list_or_reconcile_claims(self):
        self.ns["CONFIG"].allowed = False
        self.db.fetchall = AsyncMock()
        self.db.fetchone = AsyncMock()

        handled = await self.invoke("admin_publish_claims", user_id=99)

        self.assertTrue(handled)
        self.db.fetchall.assert_not_awaited()
        self.db.fetchone.assert_not_awaited()
        self.ns["safe_edit"].assert_awaited_once()

    async def test_stale_or_wrong_channel_callback_cannot_change_claim(self):
        self.db.fetchone = AsyncMock(return_value=None)
        self.db.mark_published_and_advance = AsyncMock()
        self.db.release_post_publish_claim = AsyncMock()

        handled = await self.invoke("admin_pub_done:91:22:1")

        self.assertTrue(handled)
        sql, params = self.db.fetchone.await_args.args
        self.assertIn("p.id = ? AND p.channel_db_id = ? AND p.published = 2", sql)
        self.assertIn("p.publish_claim_version = ?", sql)
        self.assertEqual(params, (91, 22, 1))
        self.db.mark_published_and_advance.assert_not_awaited()
        self.db.release_post_publish_claim.assert_not_awaited()

    async def test_legacy_callback_without_attempt_version_is_rejected(self):
        self.db.fetchone = AsyncMock()

        handled = await self.invoke("admin_pub_done:91:22")

        self.assertTrue(handled)
        self.db.fetchone.assert_not_awaited()
        self.assertIn(
            "غير صالحة",
            self.ns["safe_edit"].await_args.args[1],
        )

    async def test_delivered_confirmation_uses_atomic_completion_and_schedule(self):
        self.db.fetchone = AsyncMock(return_value={
            "post_id": 91, "channel_db_id": 22, "text": "sample",
            "publish_claim_version": 1,
            "media_type": "text", "channel_name": "Channel",
            "channel_id": -10022,
        })
        self.db.mark_published_and_advance = AsyncMock(return_value=True)

        handled = await self.invoke("admin_pub_done:91:22:1")

        self.assertTrue(handled)
        self.db.mark_published_and_advance.assert_awaited_once_with(
            22, 91, claim_version=1)

    async def test_release_requires_second_explicit_confirmation(self):
        self.db.fetchone = AsyncMock(return_value={
            "post_id": 91, "channel_db_id": 22, "text": "sample",
            "publish_claim_version": 1,
            "media_type": "text", "channel_name": "Channel",
            "channel_id": -10022,
        })
        self.db.release_post_publish_claim = AsyncMock(return_value=True)

        handled = await self.invoke("admin_pub_release:91:22:1")

        self.assertTrue(handled)
        self.db.release_post_publish_claim.assert_not_awaited()
        markup = self.ns["safe_edit"].await_args.kwargs["reply_markup"]
        buttons = [
            button
            for row in markup.inline_keyboard
            for button in row
        ]
        self.assertIn(
            "admin_pub_release_confirm:91:22:1",
            [button.callback_data for button in buttons],
        )

    async def test_confirmed_not_delivered_releases_only_matching_claim(self):
        self.db.fetchone = AsyncMock(return_value={
            "post_id": 91, "channel_db_id": 22, "text": "sample",
            "publish_claim_version": 1,
            "media_type": "text", "channel_name": "Channel",
            "channel_id": -10022,
        })
        self.db.release_post_publish_claim = AsyncMock(return_value=True)

        handled = await self.invoke("admin_pub_release_confirm:91:22:1")

        self.assertTrue(handled)
        self.db.release_post_publish_claim.assert_awaited_once_with(
            91, 22, claim_version=1)

    async def test_claim_list_only_queries_unresolved_claims(self):
        self.db.fetchall = AsyncMock(return_value=[])

        handled = await self.invoke("admin_publish_claims")

        self.assertTrue(handled)
        sql = self.db.fetchall.await_args.args[0]
        self.assertIn("p.published = 2", sql)
        self.assertIn("LEFT JOIN user_channels", sql)
        self.assertIn("LIMIT ? OFFSET ?", sql)
        self.assertEqual(self.db.fetchall.await_args.args[1], (15, 0))

    async def test_claim_list_paginates_beyond_first_fifteen(self):
        self.db.fetchval = AsyncMock(return_value=31)
        self.db.fetchall = AsyncMock(return_value=[{
            "post_id": 16, "channel_db_id": 22, "text": "sample",
            "publish_claim_version": 1,
            "channel_name": "Channel", "channel_id": -10022,
        }])

        handled = await self.invoke("admin_publish_claims:15")

        self.assertTrue(handled)
        self.assertEqual(self.db.fetchall.await_args.args[1], (15, 15))
        markup = self.ns["safe_edit"].await_args.kwargs["reply_markup"]
        callbacks = [
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
        ]
        self.assertIn("admin_publish_claims:0", callbacks)
        self.assertIn("admin_publish_claims:30", callbacks)
        self.assertIn("admin_pub_claim:16:22:1", callbacks)

    async def test_orphan_claim_is_visible_but_cannot_be_reconciled(self):
        self.db.fetchone = AsyncMock(return_value={
            "post_id": 91, "channel_db_id": 22, "text": "sample",
            "publish_claim_version": 0,
            "media_type": "text", "channel_name": None, "channel_id": None,
        })

        handled = await self.invoke("admin_pub_claim:91:22:0")

        self.assertTrue(handled)
        sql = self.db.fetchone.await_args.args[0]
        self.assertIn("LEFT JOIN user_channels", sql)
        self.assertIn("p.published = 2", sql)
        markup = self.ns["safe_edit"].await_args.kwargs["reply_markup"]
        callbacks = [
            button.callback_data
            for row in markup.inline_keyboard
            for button in row
        ]
        self.assertIn("admin_publish_claims", callbacks)
        self.assertFalse(any(
            value.startswith(("admin_pub_done:", "admin_pub_release:"))
            for value in callbacks
        ))
        self.assertIn("لم تعد موجودة", self.ns["safe_edit"].await_args.args[1])


if __name__ == "__main__":
    unittest.main()
