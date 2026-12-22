"""main() changes descriptors, hooks and signal handlers, so it needs the isolation of SV-004."""

from tests.sv_004.conftest import events as events
from tests.sv_004.conftest import process_state as process_state
