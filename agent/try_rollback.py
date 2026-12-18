import sys
from rollback import perform_rollback

# Usage: python try_rollback.py <commit>
print(perform_rollback(sys.argv[1]))