"""The fork server of `SimpleJobClient` imports this module last, after the module of
the job. Do not import it in a worker, because the import has side effects."""

import os

from onyx.utils.logger import close_log_files

# A child compares this with its parent, to see that the fork server still runs.
FORK_SERVER_PID = os.getpid()

# The fork server writes no logs. An open file would keep the disk space of a log that
# was rotated away and deleted.
close_log_files()
