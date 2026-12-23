# Copyright (c) 2026 ProtoCentral Electronics
# SPDX-License-Identifier: MIT

"""The compute tools' error type.

``code`` is the process exit status the CLI uses, with the package's usual
meanings: 1 = bad input or a local problem, 2 = the module refused or the
operation failed, 3 = no module, or no answer from it.
"""

from __future__ import annotations


class ComputeError(Exception):
    code = 1

    def __init__(self, msg: str, code: int | None = None):
        super().__init__(msg)
        if code is not None:
            self.code = code
