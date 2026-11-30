"""Pytest evidence plugin: actual collected members, terminal outcomes and omissions.

Enabled explicitly by the release runner. No collection filtering or test changes.
"""
from __future__ import annotations
import json
import os
from pathlib import Path


def pytest_addoption(parser):
    parser.addoption('--tp-case-receipt', action='store', default=None)


def pytest_configure(config):
    path = config.getoption('--tp-case-receipt')
    if path:
        config.pluginmanager.register(CaseReceipt(Path(path)), 'timepilot-case-receipt')


class CaseReceipt:
    def __init__(self, path):
        self.path = path
        self.members = []
        self.deselected = []
        self.collection_problems = []
        self.reports = {}

    def pytest_collection_finish(self, session):
        self.members = [item.nodeid for item in session.items]

    def pytest_deselected(self, items):
        self.deselected.extend(item.nodeid for item in items)

    def pytest_collectreport(self, report):
        if report.failed or report.skipped:
            self.collection_problems.append({'nodeid': report.nodeid, 'outcome': report.outcome})

    def pytest_runtest_logreport(self, report):
        self.reports.setdefault(report.nodeid, []).append({'phase': report.when, 'outcome': report.outcome})

    def pytest_sessionfinish(self, session, exitstatus):
        result = {'schema_version': 'tp-pytest-members-v1', 'exit_code': int(exitstatus),
                  'collected': self.members, 'deselected': self.deselected,
                  'collection_problems': self.collection_problems, 'reports': self.reports}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + '.pending')
        temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        os.replace(temp, self.path)
