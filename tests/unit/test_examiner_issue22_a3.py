from pathlib import Path

import yaml

WORKFLOW = Path(".github/workflows/ci.yml")


def workflow():
    return yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)


def test_pull_request_runs_container_job():
    w = workflow()
    assert 'pull_request' in w['on']
    assert not w['on']['pull_request']
    # No condition, or only the one that skips the job on a push to main.
    assert w['jobs']['container-tests'].get('if') in (None, "github.event_name != 'push'")
