import os
print("ℹ sitecustomize.py loaded in PID", os.getpid())

# Apply custom patches to Langflow
from patches.bootstrap import bootstrap_patches
bootstrap_patches()
