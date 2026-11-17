"""A fresh CLI process must resolve ORM dependencies before its first expired checkpoint."""

import subprocess
import sys


def test_fresh_task_worker_registers_foreign_keys_without_importing_the_api():
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys; from app.modules.qa import task_worker; "
            "from app.modules.qa.task_models import QaTask, QaTaskStep; "
            "assert 'app.main' not in sys.modules; "
            "targets={fk.column.table.name for model in (QaTask,QaTaskStep) "
            "for fk in model.__table__.foreign_keys}; "
            "assert {'ontology_workspace','sys_user','qa_task'} <= targets",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
