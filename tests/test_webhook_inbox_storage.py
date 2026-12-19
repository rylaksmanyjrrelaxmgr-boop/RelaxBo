"""Tests for durable Telegram webhook inbox storage primitives."""
import sqlite3
import unittest
from contextlib import asynccontextmanager

import webhook_inbox


class _SQLiteDatabase:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row

    @asynccontextmanager
    async def connection(self):
        yield self.conn

    @asynccontextmanager
    async def transaction(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    async def _execute_with_conn(self, conn, query, *params):
        cursor = conn.execute(query, params)
        return cursor.rowcount

    async def _fetchone_with_conn(self, conn, query, *params):
        row = conn.execute(query, params).fetchone()
        return dict(row) if row else None

    async def _index_exists(self, conn, table, index):
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
            (index,),
        ).fetchone()
        return row is not None

    def close(self):
        self.conn.close()


class WebhookInboxStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = _SQLiteDatabase()
        await webhook_inbox.ensure_webhook_inbox_table(self.db, "sqlite")

    async def asyncTearDown(self):
        self.db.close()

    async def test_schema_creation_is_idempotent(self):
        await webhook_inbox.ensure_webhook_inbox_table(self.db, "sqlite")
        indexes = self.db.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name=?",
            (webhook_inbox.INDEX_NAME,),
        ).fetchall()
        self.assertEqual(len(indexes), 1)

    async def test_enqueue_is_idempotent_and_claim_completes(self):
        payload = {"update_id": 101, "message": {"text": "hello"}}
        self.assertTrue(
            await webhook_inbox.enqueue_update(
                self.db, 101, payload, now=1000.0
            )
        )
        self.assertFalse(
            await webhook_inbox.enqueue_update(
                self.db, 101, payload, now=1001.0
            )
        )

        claimed = await webhook_inbox.claim_next_update(
            self.db, now=1002.0, lease_seconds=30
        )
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["update_id"], 101)
        self.assertEqual(claimed["attempts"], 1)
        self.assertFalse(
            await webhook_inbox.complete_update(
                self.db, 101, "wrong-token", now=1003.0
            )
        )
        self.assertTrue(
            await webhook_inbox.complete_update(
                self.db, 101, claimed["lock_token"], now=1004.0
            )
        )
        self.assertIsNone(
            await webhook_inbox.claim_next_update(self.db, now=1005.0)
        )

    async def test_expired_lease_can_be_reclaimed_and_old_token_is_fenced(self):
        await webhook_inbox.enqueue_update(
            self.db, 202, {"update_id": 202}, now=2000.0
        )
        first = await webhook_inbox.claim_next_update(
            self.db, now=2001.0, lease_seconds=10
        )
        self.assertIsNotNone(first)

        self.assertIsNone(
            await webhook_inbox.claim_next_update(self.db, now=2005.0)
        )
        second = await webhook_inbox.claim_next_update(
            self.db, now=2012.0, lease_seconds=10
        )
        self.assertIsNotNone(second)
        self.assertEqual(second["attempts"], 2)
        self.assertNotEqual(first["lock_token"], second["lock_token"])
        self.assertFalse(
            await webhook_inbox.complete_update(
                self.db, 202, first["lock_token"], now=2013.0
            )
        )
        self.assertTrue(
            await webhook_inbox.complete_update(
                self.db, 202, second["lock_token"], now=2014.0
            )
        )

    async def test_retry_delay_and_terminal_failure(self):
        await webhook_inbox.enqueue_update(
            self.db, 303, {"update_id": 303}, now=3000.0
        )
        first = await webhook_inbox.claim_next_update(
            self.db, now=3001.0
        )
        self.assertTrue(
            await webhook_inbox.retry_update(
                self.db, 303, first["lock_token"], "temporary",
                attempts=1, max_attempts=2, delay_seconds=20, now=3002.0,
            )
        )
        self.assertIsNone(
            await webhook_inbox.claim_next_update(self.db, now=3010.0)
        )
        second = await webhook_inbox.claim_next_update(
            self.db, now=3023.0
        )
        self.assertEqual(second["attempts"], 2)
        self.assertTrue(
            await webhook_inbox.retry_update(
                self.db, 303, second["lock_token"], "permanent",
                attempts=2, max_attempts=2, now=3024.0,
            )
        )
        self.assertIsNone(
            await webhook_inbox.claim_next_update(self.db, now=9999.0)
        )
        row = self.db.conn.execute(
            "SELECT status, last_error FROM telegram_update_inbox "
            "WHERE update_id=303"
        ).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["last_error"], "permanent")

    async def test_invalid_payload_and_update_id_are_rejected(self):
        with self.assertRaises(ValueError):
            await webhook_inbox.enqueue_update(
                self.db, True, {"update_id": 1}, now=1.0
            )
        with self.assertRaises(ValueError):
            await webhook_inbox.enqueue_update(self.db, 404, [], now=1.0)


    async def test_prune_removes_only_old_completed_rows(self):
        await webhook_inbox.enqueue_update(
            self.db, 606, {"update_id": 606}, now=1000.0
        )
        old_claim = await webhook_inbox.claim_next_update(
            self.db, now=1001.0
        )
        await webhook_inbox.complete_update(
            self.db, 606, old_claim["lock_token"], now=1002.0
        )

        await webhook_inbox.enqueue_update(
            self.db, 607, {"update_id": 607}, now=1000.0
        )
        pending_claim = await webhook_inbox.claim_next_update(
            self.db, now=1001.0
        )
        await webhook_inbox.retry_update(
            self.db, 607, pending_claim["lock_token"], "keep pending",
            attempts=1, max_attempts=3, delay_seconds=0, now=1002.0,
        )

        removed = await webhook_inbox.prune_completed_updates(
            self.db, older_than_seconds=100, now=1200.0
        )
        self.assertEqual(removed, 1)
        old_row = self.db.conn.execute(
            "SELECT 1 FROM telegram_update_inbox WHERE update_id=606"
        ).fetchone()
        pending_row = self.db.conn.execute(
            "SELECT status FROM telegram_update_inbox WHERE update_id=607"
        ).fetchone()
        self.assertIsNone(old_row)
        self.assertEqual(pending_row["status"], "pending")

    async def test_lease_renewal_is_fenced_by_current_token(self):
        await webhook_inbox.enqueue_update(
            self.db, 505, {"update_id": 505}, now=5000.0
        )
        first = await webhook_inbox.claim_next_update(
            self.db, now=5001.0, lease_seconds=5
        )
        self.assertTrue(
            await webhook_inbox.renew_update_lease(
                self.db, 505, first["lock_token"],
                now=5004.0, lease_seconds=30,
            )
        )
        self.assertIsNone(
            await webhook_inbox.claim_next_update(self.db, now=5010.0)
        )
        self.assertFalse(
            await webhook_inbox.renew_update_lease(
                self.db, 505, "stale-token",
                now=5011.0, lease_seconds=30,
            )
        )


if __name__ == "__main__":
    unittest.main()
