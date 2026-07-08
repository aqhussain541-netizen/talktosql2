"""Tests for app/schema_profiler.py."""
from sqlalchemy import create_engine
from app.schema_profiler import profile_schema, lookup_table_names, _is_sensitive_column


def _make_test_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/customer.db")
    with engine.connect() as conn:
        conn.exec_driver_sql("CREATE TABLE claim_status (id INTEGER, code TEXT, label TEXT)")
        for i, (code, label) in enumerate([("APPROVED", "Approved"), ("PENDING", "Pending"), ("REJECTED", "Rejected")]):
            conn.exec_driver_sql(f"INSERT INTO claim_status VALUES ({i}, '{code}', '{label}')")

        conn.exec_driver_sql("CREATE TABLE claims (id INTEGER, amount DECIMAL, status_code TEXT, patient_ssn TEXT)")
        for i in range(50):
            null_amt = "NULL" if i % 10 == 0 else str(100 + i)
            conn.exec_driver_sql(f"INSERT INTO claims VALUES ({i}, {null_amt}, 'APPROVED', '111-22-{i:04d}')")
        conn.commit()
    return engine


def _schema():
    return {
        "claim_status": {"columns": [{"name": "id", "type": "INT"}, {"name": "code", "type": "TEXT"}, {"name": "label", "type": "TEXT"}]},
        "claims": {"columns": [{"name": "id", "type": "INT"}, {"name": "amount", "type": "DECIMAL"},
                                {"name": "status_code", "type": "TEXT"}, {"name": "patient_ssn", "type": "TEXT"}]},
    }


def test_detects_lookup_table(tmp_path):
    engine = _make_test_db(tmp_path)
    profile = profile_schema(engine, _schema(), include_sample_values=True)
    assert profile["claim_status"]["is_lookup_table"] is True


def test_does_not_misclassify_small_transactional_table_as_lookup(tmp_path):
    # Regression guard: a real bug found during manual testing — a small table
    # with a sensitive/business column (patient_ssn, amount) must NOT be
    # flagged as a lookup table just because it happens to have few rows/columns.
    engine = _make_test_db(tmp_path)
    profile = profile_schema(engine, _schema(), include_sample_values=True)
    assert profile["claims"]["is_lookup_table"] is False


def test_sensitive_column_never_gets_sample_values(tmp_path):
    engine = _make_test_db(tmp_path)
    profile = profile_schema(engine, _schema(), include_sample_values=True)
    assert "sample_values" not in profile["claims"]["columns"]["patient_ssn"]


def test_non_sensitive_column_gets_sample_values_when_opted_in(tmp_path):
    engine = _make_test_db(tmp_path)
    profile = profile_schema(engine, _schema(), include_sample_values=True)
    assert "sample_values" in profile["claim_status"]["columns"]["code"]


def test_sample_values_absent_by_default(tmp_path):
    engine = _make_test_db(tmp_path)
    profile = profile_schema(engine, _schema(), include_sample_values=False)
    assert "sample_values" not in profile["claim_status"]["columns"]["code"]


def test_null_percentage_computed_correctly(tmp_path):
    engine = _make_test_db(tmp_path)
    profile = profile_schema(engine, _schema())
    # every 10th row (i % 10 == 0) has a NULL amount, out of 50 rows -> 10%
    assert profile["claims"]["columns"]["amount"]["null_pct_sampled"] == 10.0


def test_lookup_table_names_helper():
    fake_profile = {
        "claim_status": {"is_lookup_table": True},
        "claims": {"is_lookup_table": False},
    }
    assert lookup_table_names(fake_profile) == ["claim_status"]


def test_is_sensitive_column_detects_common_patterns():
    assert _is_sensitive_column("patient_ssn") is True
    assert _is_sensitive_column("password") is True
    assert _is_sensitive_column("salary") is True
    assert _is_sensitive_column("customer_name") is False
    assert _is_sensitive_column("amount") is False


def test_table_error_does_not_abort_whole_profiling_run(tmp_path):
    engine = _make_test_db(tmp_path)
    schema_with_bad_table = _schema()
    schema_with_bad_table["nonexistent_table"] = {"columns": [{"name": "id", "type": "INT"}]}
    profile = profile_schema(engine, schema_with_bad_table)
    assert "error" in profile["nonexistent_table"]
    assert "error" not in profile["claim_status"]  # the rest of the run still succeeded
