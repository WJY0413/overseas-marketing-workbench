"""Test-only Workbench setup shared by the database-backed route tests."""
from functools import cached_property
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings


class WorkbenchCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = cls.enterClassContext(TemporaryDirectory())
        settings = Settings(_env_file=None, database_url="sqlite://", workbench_data_dir=folder, dry_run_email=True)
        with patch("app.config.get_settings", return_value=settings):
            from app import main
        # main 可能已由其他测试类导入，需替换其持有的配置入口。
        cls.enterClassContext(patch.object(main, "get_settings", return_value=settings))
        cls.main = main

    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

    @cached_property
    def session(self):
        return self.enterContext(Session(self.engine))
