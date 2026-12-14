"""Post the browser's form fields through FastAPI without a server or app startup."""
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from urllib.parse import urlencode

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings


class FollowupCadenceFormTests(IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        settings = Settings(_env_file=None, database_url="sqlite://", workbench_data_dir=folder)
        with patch("app.config.get_settings", return_value=settings):
            from app import main
        self.main = main
        self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

        def session_override():
            with Session(self.engine) as session:
                yield session

        self.enterContext(patch.dict(main.app.dependency_overrides, {main.get_session: session_override}))
        with Session(self.engine) as session:
            session.add(main.EmailTemplate(id=1, name="Example", template_type="follow_up",
                                           subject="Review", body_html="<p>Follow up</p>"))
            session.commit()

    async def post(self, **fields):
        body = urlencode(fields).encode()
        scope = {"type": "http", "method": "POST", "path": "/followup-cadence", "query_string": b"",
                 "headers": [(b"content-type", b"application/x-www-form-urlencoded")]}
        messages = []

        async def receive():
            return {"type": "http.request", "body": body}

        async def send(message):
            messages.append(message)

        await self.main.app(scope, receive, send)
        self.assertEqual(messages[0]["status"], 303, messages)
        with Session(self.engine) as session:
            rule = self.main.get_followup_cadence(session)
            return rule.enabled, rule.template_id, rule.priorities

    async def test_blank_template_disables_cadence_but_cannot_enable_it(self):
        enabled = await self.post(enabled="true", template_id="1", priorities="A")
        self.assertEqual(enabled, (True, 1, ("A",)))
        with Session(self.engine) as session:
            self.main.delete_template(1, session)

        # The unchecked checkbox is omitted. The empty select is still posted.
        disabled = await self.post(template_id="", priorities="B")
        self.assertEqual(disabled, (False, None, ("B",)))
        for invalid in ("", "0", "-1", "1", "99"):
            with self.subTest(template_id=invalid):
                self.assertEqual(await self.post(enabled="true", template_id=invalid, priorities="C"), disabled)
