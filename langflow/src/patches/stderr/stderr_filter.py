# Hooks into stderr to hide specific warnings (or other log items) that are not directly actionable by us. This is to
# prevent flooding of the logs that makes it difficult to diagnose anything else.

class StderrFilter:
    def __init__(self, original):
        self._original = original

    # Returns early to swallow noisy warnings (or other log items) that we can't directly action.
    # WHEN ADDING NEW FILTERS: please include a comment with the full log line being filtered.
    def write(self, data):

        # /app/.venv/lib/python3.12/site-packages/anyio/streams/memory.py:189: ResourceWarning: Unclosed <MemoryObjectReceiveStream at 7fc1449da240>
        # warnings.warn(
        # ResourceWarning: Enable tracemalloc to get the object allocation traceback
        if "MemoryObjectReceiveStream" in data and "Unclosed" in data:
            return

        # /app/.venv/lib/python3.12/site-packages/lfx/schema/cross_module.py:48: PydanticDeprecatedSince211: Accessing the 'model_fields' attribute on the instance is deprecated. Instead, you should access this attribute from the model class. Deprecated in Pydantic V2.11 to be removed in V3.0.
        #  if not hasattr(instance, "model_fields"):
        if "PydanticDeprecatedSince211" in data and "model_fields" in data:
            return

        # Otherwise... write to the original stderr.
        self._original.write(data)

    def __getattr__(self, name):
        # Delegate every other method to the original stderr.
        return getattr(self._original, name)
