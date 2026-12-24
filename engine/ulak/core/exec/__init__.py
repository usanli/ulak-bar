"""Command execution (DESIGN.md section 10).

`runner` holds `CommandRunner`, `CommandOutput` and the output helpers
`truncate_output`, `filter_output` and `strip_ansi`. The command policy is
`ulak.core.policy.CommandPolicy`; process tree termination is
`ulak.platform.procs.kill_tree`.
"""

from __future__ import annotations

from ulak.core.exec.runner import (
    CommandOutput,
    CommandRunner,
    filter_output,
    strip_ansi,
    truncate_output,
)

__all__ = ["CommandOutput", "CommandRunner", "filter_output", "strip_ansi", "truncate_output"]
