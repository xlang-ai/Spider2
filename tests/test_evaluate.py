import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LITE_EVAL_PATH = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "evaluate.py"
SNOW_EVAL_PATH = REPO_ROOT / "spider2-snow" / "evaluation_suite" / "evaluate.py"
DBT_UTILS_PATH = REPO_ROOT / "spider2-dbt" / "evaluation_suite" / "eval_utils.py"
LITE_GOLD_DIR = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "gold" / "exec_result"


def _load_module(module_name: str, file_path: Path, tmp_path: Path):
    """Import a Spider2 evaluation module without polluting the repo with log.txt."""
    old_stdout, old_stderr = sys.stdout, sys.stderr
    old_cwd = Path.cwd()
    os_chdir_dir = tmp_path / f"_import_{module_name}"
    os_chdir_dir.mkdir(parents=True, exist_ok=True)

    os.chdir(os_chdir_dir)
    try:
        spec = importlib.util.spec_from_file_location(module_name, file_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if hasattr(sys.stdout, "close") and sys.stdout is not old_stdout:
            sys.stdout.close()
        sys.stdout, sys.stderr = old_stdout, old_stderr
        os.chdir(old_cwd)


@pytest.fixture(scope="module")
def eval_modules(tmp_path_factory):
    base = tmp_path_factory.mktemp("spider2_imports")
    lite = _load_module("spider2_lite_evaluate_test", LITE_EVAL_PATH, base)
    snow = _load_module("spider2_snow_evaluate_test", SNOW_EVAL_PATH, base)
    dbt = _load_module("spider2_dbt_eval_utils_test", DBT_UTILS_PATH, base)
    return {"lite": lite, "snow": snow, "dbt": dbt}


# ---------------------------------------------------------------------------
# SP-1: SQLite path, missing-db guard, and Snowflake execution in spider2-lite
# ---------------------------------------------------------------------------


def test_sqlite_missing_db_does_not_create_empty_file(eval_modules, tmp_path):
    lite = eval_modules["lite"]
    missing_db = tmp_path / "does_not_exist.sqlite"
    assert not missing_db.exists()

    ok, err = lite.get_sqlite_result(
        str(missing_db),
        "SELECT 1",
        save_dir=str(tmp_path / "out"),
        file_name="local001.csv",
        instance_id="local001",
    )

    assert ok is False
    assert "SQLite database file not found" in err
    assert not missing_db.exists(), "Missing SQLite file must not be created on disk"


def test_sqlite_valid_db_executes_and_saves_csv(eval_modules, tmp_path):
    lite = eval_modules["lite"]
    db_path = tmp_path / "sample.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE items (id INTEGER, name TEXT)")
        conn.execute("INSERT INTO items VALUES (1, 'alpha'), (2, 'beta')")
        conn.commit()
    finally:
        conn.close()

    out_dir = tmp_path / "out"
    ok, err = lite.get_sqlite_result(
        str(db_path),
        "SELECT id, name FROM items ORDER BY id",
        save_dir=str(out_dir),
        file_name="local001.csv",
        instance_id="local001",
    )

    assert ok is True
    assert err is None
    df = pd.read_csv(out_dir / "local001.csv")
    assert df.to_dict(orient="list") == {"id": [1, 2], "name": ["alpha", "beta"]}


def test_evaluate_spider2sql_uses_spider2_localdb_dir(eval_modules, tmp_path, monkeypatch):
    lite = eval_modules["lite"]
    pred_dir = tmp_path / "preds"
    pred_dir.mkdir()
    (pred_dir / "local002.sql").write_text("SELECT 1;")

    captured_sqlite_dirs = []

    def fake_eval_single(
        instance_id,
        eval_standard_dict,
        spider2sql_metadata,
        pred_result_dir,
        gold_result_dir,
        temp_dir,
        result_csv_dir=None,
        timeout=60,
        sqlite_base_dir=None,
    ):
        captured_sqlite_dirs.append(sqlite_base_dir)
        return {
            "instance_id": instance_id,
            "score": 1,
            "pred_sql": "SELECT 1;",
            "error_info": None,
        }

    monkeypatch.setattr(lite, "evaluate_single_sql_instance", fake_eval_single)

    args = SimpleNamespace(
        mode="sql",
        result_dir=str(pred_dir),
        gold_dir=str(REPO_ROOT / "spider2-lite" / "evaluation_suite" / "gold"),
        max_workers=1,
        timeout=30,
    )
    lite.evaluate_spider2sql(args, tmp_path / "temp")

    expected = REPO_ROOT / "spider2-lite" / "resource" / "databases" / "spider2-localdb"
    assert captured_sqlite_dirs == [expected]


def test_snowflake_sql_instance_dispatches_and_scores(eval_modules, tmp_path, monkeypatch):
    lite = eval_modules["lite"]
    monkeypatch.chdir(tmp_path)

    cred_path = tmp_path / "snowflake_credential.json"
    cred_path.write_text(
        json.dumps(
            {
                "user": "test_user",
                "password": "test_password",
                "account": "TEST-ACCOUNT",
            }
        )
    )

    connect_calls = []
    closed = {"cursor": False, "conn": False}

    class FakeProgrammingError(Exception):
        pass

    class FakeCursor:
        description = (("val",),)

        def execute(self, query):
            self.query = query

        def fetchall(self):
            return [(42,)]

        def close(self):
            closed["cursor"] = True

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def close(self):
            closed["conn"] = True

    def fake_connect(**kwargs):
        connect_calls.append(kwargs)
        return FakeConn()

    fake_snowflake = SimpleNamespace(
        connector=SimpleNamespace(
            connect=fake_connect,
            errors=SimpleNamespace(ProgrammingError=FakeProgrammingError),
        )
    )
    monkeypatch.setattr(lite, "snowflake", fake_snowflake)

    pred_dir = tmp_path / "preds"
    pred_dir.mkdir()
    (pred_dir / "sf_bq029.sql").write_text("```sql\nSELECT 42 AS val\n```")

    gold_dir = tmp_path / "gold_exec"
    gold_dir.mkdir()
    pd.DataFrame({"val": [42]}).to_csv(gold_dir / "sf_bq029.csv", index=False)

    result_csv_dir = tmp_path / "saved_csv"
    res = lite.evaluate_single_sql_instance(
        instance_id="sf_bq029",
        eval_standard_dict={"sf_bq029": {"condition_cols": [], "ignore_order": False}},
        spider2sql_metadata={"sf_bq029": {"db": "PATENTS"}},
        pred_result_dir=str(pred_dir),
        gold_result_dir=str(gold_dir),
        temp_dir=tmp_path / "temp",
        result_csv_dir=str(result_csv_dir),
        timeout=45,
        sqlite_base_dir=tmp_path,
    )

    assert res["score"] == 1
    assert res["error_info"] is None
    assert len(connect_calls) == 1
    assert connect_calls[0]["database"] == "PATENTS"
    assert connect_calls[0]["session_parameters"]["STATEMENT_TIMEOUT_IN_SECONDS"] == 45
    assert closed == {"cursor": True, "conn": True}
    assert (result_csv_dir / "sf_bq029.csv").exists()


def test_snowflake_timeout_empty_and_missing_mapping(eval_modules, tmp_path, monkeypatch):
    lite = eval_modules["lite"]
    monkeypatch.chdir(tmp_path)
    (tmp_path / "snowflake_credential.json").write_text(
        json.dumps({"user": "u", "password": "p", "account": "a"})
    )

    class FakeProgrammingError(Exception):
        pass

    closed = {"cursor": 0, "conn": 0}

    class TimeoutCursor:
        description = None

        def execute(self, query):
            raise FakeProgrammingError("STATEMENT_TIMEOUT: SQL execution canceled")

        def close(self):
            closed["cursor"] += 1

    class EmptyCursor:
        description = (("val",),)

        def execute(self, query):
            pass

        def fetchall(self):
            return []

        def close(self):
            closed["cursor"] += 1

    cursors = iter([TimeoutCursor(), EmptyCursor()])

    class FakeConn:
        def cursor(self):
            return next(cursors)

        def close(self):
            closed["conn"] += 1

    fake_snowflake = SimpleNamespace(
        connector=SimpleNamespace(
            connect=lambda **kwargs: FakeConn(),
            errors=SimpleNamespace(ProgrammingError=FakeProgrammingError),
        )
    )
    monkeypatch.setattr(lite, "snowflake", fake_snowflake)

    ok, err = lite.get_snowflake_sql_result(
        "SELECT 1",
        "PATENTS",
        True,
        save_dir=str(tmp_path / "out"),
        file_name="sf_timeout.csv",
        timeout=15,
        instance_id="sf_timeout",
    )
    assert ok is False
    assert "timed out after 15 seconds" in err

    ok, err = lite.get_snowflake_sql_result(
        "SELECT 1 WHERE 1=0",
        "PATENTS",
        True,
        save_dir=str(tmp_path / "out"),
        file_name="sf_empty.csv",
        timeout=15,
        instance_id="sf_empty",
    )
    assert ok is False
    assert "No data found" in err
    assert closed == {"cursor": 2, "conn": 2}

    pred_dir = tmp_path / "preds"
    pred_dir.mkdir()
    (pred_dir / "sf_missing.sql").write_text("SELECT 1")
    res = lite.evaluate_single_sql_instance(
        instance_id="sf_missing",
        eval_standard_dict={"sf_missing": {"condition_cols": [], "ignore_order": False}},
        spider2sql_metadata={},
        pred_result_dir=str(pred_dir),
        gold_result_dir=str(tmp_path),
        temp_dir=tmp_path / "temp",
        sqlite_base_dir=tmp_path,
    )
    assert res["score"] == 0
    assert "Missing database mapping" in res["error_info"]


def test_lite_evaluate_importable_without_snowflake_connector(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "snowflake", None)
    monkeypatch.setitem(sys.modules, "snowflake.connector", None)

    mod = _load_module("spider2_lite_no_sf_test", LITE_EVAL_PATH, tmp_path)
    ok, err = mod.get_snowflake_sql_result("SELECT 1", "PATENTS", True, save_dir=str(tmp_path))
    assert ok is False
    assert "snowflake" in err.lower()


# ---------------------------------------------------------------------------
# SP-3: Boolean vs numeric comparison in compare_pandas_table across all suites
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("suite", ["lite", "snow", "dbt"])
@pytest.mark.parametrize("ignore_order", [False, True])
def test_compare_pandas_table_bool_vs_numeric_rejected(eval_modules, suite, ignore_order):
    cmp_fn = eval_modules[suite].compare_pandas_table

    gold_true = pd.DataFrame({"flag": [True]})
    gold_false = pd.DataFrame({"flag": [False]})
    gold_mixed = pd.DataFrame({"flag": [True, False]})

    assert cmp_fn(pd.DataFrame({"flag": [True]}), gold_true, ignore_order=ignore_order) == 1
    assert cmp_fn(pd.DataFrame({"flag": [False]}), gold_false, ignore_order=ignore_order) == 1
    assert cmp_fn(pd.DataFrame({"flag": [np.bool_(True)]}), gold_true, ignore_order=ignore_order) == 1
    assert cmp_fn(pd.DataFrame({"flag": [False, True]}), gold_mixed, ignore_order=True) == 1

    # Numeric approximations and 0/1 ints must NOT match booleans
    for bad_true in [1, 1.0, 1.009, 0.995, False]:
        assert (
            cmp_fn(pd.DataFrame({"flag": [bad_true]}), gold_true, ignore_order=ignore_order) == 0
        ), f"{suite}: {bad_true!r} should not match True"

    for bad_false in [0, 0.0, 0.009, -0.009, True]:
        assert (
            cmp_fn(pd.DataFrame({"flag": [bad_false]}), gold_false, ignore_order=ignore_order) == 0
        ), f"{suite}: {bad_false!r} should not match False"

    # Symmetric check: numeric gold must not match boolean prediction
    assert cmp_fn(gold_true, pd.DataFrame({"val": [1.009]}), ignore_order=ignore_order) == 0
    assert cmp_fn(gold_false, pd.DataFrame({"val": [-0.009]}), ignore_order=ignore_order) == 0

    # Regular numeric tolerance remains intact
    assert cmp_fn(pd.DataFrame({"val": [1.005]}), pd.DataFrame({"val": [1.0]}), ignore_order=ignore_order) == 1
    assert cmp_fn(pd.DataFrame({"val": [1.05]}), pd.DataFrame({"val": [1.0]}), ignore_order=ignore_order) == 0


@pytest.mark.parametrize(
    "csv_name",
    ["bq112_a.csv", "bq162_d.csv", "bq360_a.csv", "ga010_b.csv", "sf_bq350_a.csv"],
)
def test_shipped_boolean_gold_tasks(eval_modules, csv_name):
    lite = eval_modules["lite"]
    gold_df = pd.read_csv(LITE_GOLD_DIR / csv_name)

    assert lite.compare_pandas_table(gold_df, gold_df, ignore_order=True) == 1
    assert lite.compare_pandas_table(gold_df, gold_df, ignore_order=False) == 1

    # Substitute every boolean column with float values inside the 1e-2 tolerance of 1.0 / 0.0
    corrupted_float = gold_df.copy()
    corrupted_int = gold_df.copy()
    bool_cols = [c for c in gold_df.columns if gold_df[c].dtype == bool]
    assert bool_cols, f"Expected boolean column in {csv_name}"
    for col in bool_cols:
        corrupted_float[col] = gold_df[col].map({True: 1.009, False: -0.009})
        corrupted_int[col] = gold_df[col].map({True: 1, False: 0})

    assert lite.compare_pandas_table(corrupted_float, gold_df, ignore_order=True) == 0
    assert lite.compare_pandas_table(corrupted_int, gold_df, ignore_order=True) == 0


@pytest.mark.parametrize("csv_name", ["sf018_a.csv", "sf_bq043_f.csv"])
def test_shipped_mixed_bool_nan_gold_tasks_self_match(eval_modules, csv_name):
    lite = eval_modules["lite"]
    snow = eval_modules["snow"]
    gold_df = pd.read_csv(LITE_GOLD_DIR / csv_name)

    for mod in (lite, snow):
        assert mod.compare_pandas_table(gold_df, gold_df, ignore_order=False) == 1
        assert mod.compare_pandas_table(gold_df, gold_df, ignore_order=True) == 1
