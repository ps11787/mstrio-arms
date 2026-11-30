from pathlib import Path
from types import ModuleType
from types import SimpleNamespace

import pandas as pd
import pytest

from mstrio.object_management.migration.package import ValidationStatus


source = (Path(__file__).resolve().parents[1] / "create_package_workstation.py").read_text()
assert source.count("$request_id") == 1
script = ModuleType("create_package_workstation")
exec(compile(source.replace("$request_id", "12"), "create_package_workstation.py", "exec"), script.__dict__)


def test_workstation_placeholder_passes_request_id_to_main():
    captured = []
    workstation_source = source.replace("$request_id", "12").replace(
        'if __name__ == "__main__":',
        'if __name__ == "__main__":\n    main = capture',
    )
    exec(compile(workstation_source, "create_package_workstation.py", "exec"), {
        "__name__": "__main__",
        "capture": captured.append,
    })
    assert captured == [12]


@pytest.mark.parametrize("validation_enabled", [False, True])
def test_configured_credentials_are_used_for_package_and_target_validation(monkeypatch, validation_enabled):
    connections = []
    queries = []
    validation_calls = []
    frame = pd.DataFrame([{
        "Project@Name": "Wrong Source",
        "Project@ID": "C" * 32,
        "Migration Obj@Content Path": "Wrong Path",
        "Migration Obj@Name": "Wrong Package",
        "Migration Obj@GUID": "",
        "Request@ID": 11,
        "Target Project@NAME": "Wrong Target",
    }, {
        "Project@Name": "Source",
        "Project@ID": "A" * 32,
        "Migration Obj@Content Path": "Public Objects",
        "Migration Obj@Name": "Test Package",
        "Migration Obj@GUID": "",
        "Request@ID": 12.0,
        "Target Project@NAME": "Target",
    }])
    if not validation_enabled:
        frame = frame.drop(columns=["Target Project@NAME"])

    def connect(*args, **kwargs):
        connection = object()
        connections.append((args, kwargs, connection))
        return connection

    class FakeDatasource:
        def __init__(self, **kwargs):
            pass

        def execute_query(self, *, query, project_id):
            queries.append(query)

    class FakeMigration:
        id = "package:created"
        validation = SimpleNamespace(
            status=ValidationStatus.VALIDATED,
            progress=100,
            message=None,
            creation_date=None,
            last_update_date=None,
        )

        def __init__(self, *args, **kwargs):
            pass

        @staticmethod
        def build_package_config(**kwargs):
            return kwargs["content"]

        @staticmethod
        def create_object_migration(*args, **kwargs):
            pass

        def trigger_validation(self, **kwargs):
            validation_calls.append(kwargs)

    monkeypatch.setattr(script, "ENABLE_VALIDATION", validation_enabled)
    monkeypatch.setattr(script, "Connection", connect)
    monkeypatch.setattr(script, "DatasourceInstance", FakeDatasource)
    monkeypatch.setattr(
        script,
        "Report",
        lambda **kwargs: SimpleNamespace(to_dataframe=lambda: frame),
    )
    monkeypatch.setattr(
        script,
        "Folder",
        lambda *args, **kwargs: SimpleNamespace(get_contents=lambda: []),
    )
    monkeypatch.setattr(script, "_resolve_folder_id", lambda *args: "folder")
    monkeypatch.setattr(
        script,
        "_collect_package_dependencies",
        lambda *args, **kwargs: [{
            "id": "B" * 32,
            "type": "metric",
            "name": "Metric",
            "location": "Public Objects",
            "date_created": None,
            "date_modified": None,
        }],
    )
    monkeypatch.setattr(script, "_delete_existing_migration_if_present", lambda *args, **kwargs: None)
    monkeypatch.setattr(script, "Migration", FakeMigration)

    assert script.main("12") == 0

    assert len(connections) == (3 if validation_enabled else 2)
    assert all(call[0] == (script.BASE_URL, script.LOGIN, script.PASSWORD) for call in connections)
    assert connections[0][1]["project_id"] == script.PROJECT_ID
    assert connections[1][1]["project_id"] == "A" * 32
    if validation_enabled:
        assert connections[2][1]["project_name"] == "Target"
        assert validation_calls == [{
            "target_env": connections[2][2],
            "target_project_name": "Target",
        }]
    else:
        assert validation_calls == []
    assert any("Package Created with mstrio" in query for query in queries)
    assert all("request_id=11" not in query for query in queries)
    assert any("request_id=12" in query for query in queries)


@pytest.mark.parametrize("target_fields", [
    {},
    {"Target Project@NAME": ""},
    {"Target Project@NAME": "   "},
    {"Target Project@NAME": None},
    {"Target Project@NAME": float("nan")},
    {"Target Project@NAME": pd.NA},
])
def test_validation_requires_target_before_package_processing(monkeypatch, target_fields):
    connections = []
    queries = []
    monkeypatch.setattr(script, "ENABLE_VALIDATION", True)
    monkeypatch.setattr(script, "Connection", lambda *args, **kwargs: connections.append(kwargs))
    monkeypatch.setattr(script, "DatasourceInstance", lambda **kwargs: SimpleNamespace(
        execute_query=lambda **kwargs: queries.append(kwargs),
    ))
    frame = pd.DataFrame([{"Request@ID": 12, **target_fields}])
    monkeypatch.setattr(script, "Report", lambda **kwargs: SimpleNamespace(to_dataframe=lambda: frame))

    with pytest.raises(ValueError, match="Validation requires.*Target Project@NAME"):
        script.main(12)
    assert len(connections) == 1
    assert queries == []


@pytest.mark.parametrize("ids", [[], [11], [12, 12]])
def test_missing_or_duplicate_request_stops_before_processing(monkeypatch, ids):
    closed = []
    connection = SimpleNamespace(close=lambda: closed.append(True))
    monkeypatch.setattr(script, "Connection", lambda *args, **kwargs: connection)
    monkeypatch.setattr(script, "DatasourceInstance", lambda **kwargs: object())
    frame = pd.DataFrame({"Request@ID": ids})
    monkeypatch.setattr(script, "Report", lambda **kwargs: SimpleNamespace(to_dataframe=lambda: frame))

    with pytest.raises(ValueError, match="Expected exactly one request with ID 12"):
        script.main(12)
    assert closed == [True]


@pytest.mark.parametrize("value", ["", "12; DROP TABLE x", "12.5", None, True])
def test_invalid_request_id_stops_before_connecting(monkeypatch, value):
    monkeypatch.setattr(script, "Connection", lambda *args, **kwargs: pytest.fail("Unexpected connection"))
    with pytest.raises(ValueError, match="must be an integer request ID"):
        script.main(value)
