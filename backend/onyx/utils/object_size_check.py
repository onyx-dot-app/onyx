import gc
import sys
from types import FunctionType, ModuleType


def deep_getsizeof(root: object) -> int:
    """The bytes of ``root`` and of all that it refers to, without code. Each
    object counts one time."""
    seen: dict[int, object] = {}
    stack = [root]
    while stack:
        item = stack.pop()
        if id(item) in seen or isinstance(item, (type, ModuleType, FunctionType)):
            continue
        seen[id(item)] = item
        stack.extend(gc.get_referents(item))
        if isinstance(item, dict):
            # get_referents leaves out the keys of a dict with only text keys.
            stack.extend(item)
    return sum(sys.getsizeof(item) for item in seen.values())
