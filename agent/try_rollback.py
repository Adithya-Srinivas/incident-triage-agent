import sys
from rollback import perform_rollback, to_text

print(to_text(perform_rollback(sys.argv[1])))