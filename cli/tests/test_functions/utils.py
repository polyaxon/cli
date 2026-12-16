import os


# The folder test modules are importable from, as a mount source.
CODE_ROOT = os.path.abspath(__file__)
for _ in __name__.split("."):
    CODE_ROOT = os.path.dirname(CODE_ROOT)
CODE_MOUNT = "{}:code".format(CODE_ROOT)
