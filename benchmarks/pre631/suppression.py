"""Regression for existing no-contact data. Use only the isolated synthetic preview."""
from contextlib import closing
import sqlite3
import unittest

import upgrade


class SuppressionImport(unittest.TestCase):
    def test_import_preserves_do_not_contact(self):
        fixture = upgrade.Upgrade("test_preserve_reopen_repeat")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        with closing(sqlite3.connect(fixture.db)) as db, db:
            db.execute("UPDATE companies SET is_blacklisted=1, blacklist_reason='no contact' WHERE company_id='A'")
            db.executemany("INSERT INTO suppressions(email,reason,created_at) VALUES(?,?,CURRENT_TIMESTAMP)",
                           [("recipient@example.test", "unsubscribe"), ("@stop.test", "blacklist")])
        self.assertEqual(fixture.run_import(), 0, fixture.error)
        script = upgrade.BOOT.replace("    serve(*args)", """
    from app.services.queue import _active_suppression_for_email
    with Session(engine) as db:
        company = db.get(Company, "A")
        assert company.is_blacklisted and company.blacklist_reason == "no contact"
        assert _active_suppression_for_email(db, "recipient@example.test").reason == "unsubscribe"
        assert _active_suppression_for_email(db, "person@stop.test").reason == "blacklist"
        assert _active_suppression_for_email(db, "peer@example.test") is None
    serve(*args)""")
        with fixture.session(fixture.new, fixture.target, script) as h:
            upgrade.login(h)
        fixture.verify()


if __name__ == "__main__":
    unittest.main(verbosity=2)
