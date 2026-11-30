"""Runtime diagnostics and independently planned business gates."""
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient
from timepilot.runtime_health import RuntimeHealth
from timepilot.worker_supervisor import queue_summary
from scripts import accept_interaction_release as gate


def test_runtime_health_real_measurements(tmp_path):
    psutil = pytest.importorskip('psutil')
    health = RuntimeHealth(tmp_path)
    first = health.snapshot()
    assert first['process']['cpu_percent'] is None
    assert first['process']['rss_bytes'] > 0
    assert first['process']['threads'] > 0
    assert first['host_memory']['total_bytes'] == psutil.virtual_memory().total
    assert first['data_volume']['total_bytes'] >= first['data_volume']['free_bytes'] >= 0
    time.sleep(.26)
    second = health.snapshot()
    assert second['process']['cpu_percent'] >= 0
    assert second['process']['cpu_interval_seconds'] >= .25
    assert 'pid' not in second['process'] and str(tmp_path) not in str(second)


def test_resource_missing_is_not_zero(tmp_path, monkeypatch):
    import shutil
    def fail(_):
        raise OSError('private path')
    monkeypatch.setattr(shutil, 'disk_usage', fail)
    result = RuntimeHealth(tmp_path).snapshot()
    assert result['data_volume'] is None
    assert 'data_volume' in result['unavailable']
    assert 'private path' not in str(result)


def test_forecast_and_tabular_queue_counts(tmp_path):
    class Catalog:
        def _db(self):
            db = sqlite3.connect(tmp_path/'catalog.db')
            db.row_factory = sqlite3.Row
            return db
    with Catalog()._db() as db:
        for table, column in [('df_partition_forecasts','status'),('df_cycle_slots','status'),('model_task_runs','state')]:
            db.execute(f'CREATE TABLE {table}({column} TEXT,private TEXT)')
            db.executemany(f'INSERT INTO {table} VALUES (?,?)',[('queued','secret'),('queued','secret'),('running','secret')])
    report = queue_summary(Catalog())
    for table in ('df_partition_forecasts','df_cycle_slots','model_task_runs'):
        assert report[table]['counts']=={'queued':2,'running':1}
    assert 'secret' not in str(report)
    assert not report['feature_jobs']['available']


def test_real_http_runtime_health(tmp_path):
    from timepilot.api import create_app
    with TestClient(create_app(home=tmp_path, embedded_worker=False)) as client:
        first = client.get('/api/v1/system/workers')
        assert first.status_code == 200, first.text
        data = first.json()
        assert data['resources']['scope']=='api_process_and_data_volume'
        assert data['deployment']=='external'
        assert 'df_partition_forecasts' in data['queues']
        assert 'model_task_runs' in data['queues']
        assert str(tmp_path) not in str(data['resources'])
        assert client.get('/api/v1/health').json()['status']=='ok'


def test_business_gates_do_not_depend_on_native_runtime(tmp_path):
    items={row[0]:row for row in gate.plan(tmp_path)}
    for name in ('business_http','model_maintenance_http'):
        assert items[name][-1] is False
        assert '--out' in items[name][1]
    assert items['native_live'][-1] is True
