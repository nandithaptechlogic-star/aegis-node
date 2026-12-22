import importlib
import os
import sys
from pathlib import Path
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
SERVER_DIR = ROOT_DIR / "aegis_server"
AGENT_DIR = ROOT_DIR / "aegis_agent"

sys.path.insert(0, str(SERVER_DIR))
sys.path.insert(0, str(AGENT_DIR))


@pytest.fixture(scope="session")
def test_env(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("aegis_test")
    db_file = tmp / "test_aegis.db"
    model_file = tmp / "test_model.joblib"
    os.environ["AEGIS_ENV"] = "development"
    os.environ["AEGIS_DATABASE_URL"] = f"sqlite:///{db_file}"
    os.environ["AEGIS_MODEL_PATH"] = str(model_file)
    os.environ["AEGIS_SECRET_KEY"] = "test-secret-key-for-pytest-only-1234567890"
    os.environ["AEGIS_ADMIN_USER"] = "admin"
    os.environ["AEGIS_ADMIN_PASSWORD"] = "AdminStrongPass123!"
    os.environ["AEGIS_ENROLL_KEY"] = "test-enroll-key-xyz"
    os.environ["AEGIS_DEV_SEED"] = "false"
    os.environ["AEGIS_ALLOW_PRIVATE_WEBHOOKS"] = "false"
    return tmp


@pytest.fixture()
def client(test_env):
    from fastapi.testclient import TestClient
    from app import config, db, errors, logging_setup, main, ml, models, pipeline, retention, security

    # Reload in strict dependency order so ORM models stay bound to the active db.Base metadata
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(models)
    importlib.reload(errors)
    importlib.reload(logging_setup)
    importlib.reload(retention)
    importlib.reload(ml)
    importlib.reload(security)
    importlib.reload(pipeline)
    importlib.reload(main)

    pipeline.reset_state()
    security.reset_security_state()

    with TestClient(main.app) as c:
        yield c
