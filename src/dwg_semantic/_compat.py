"""Legacy module aliases for the former flat dwg_semantic namespace."""
from importlib import import_module
import sys
from types import ModuleType


class _ForwardedModule(ModuleType):
    def __getattribute__(self, name):
        exports = ModuleType.__getattribute__(self, "_legacy_exports")
        if name in exports:
            owner, attribute = exports[name]
            return getattr(import_module(owner), attribute)
        return ModuleType.__getattribute__(self, name)

    def __getattr__(self, name):
        if name == "__all__":
            return [attribute for attribute in dir(self) if not attribute.startswith("_")]
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name, value):
        exports = self._legacy_exports
        if name in exports:
            owner, attribute = exports[name]
            setattr(import_module(owner), attribute, value)
        else:
            ModuleType.__setattr__(self, name, value)

    def __delattr__(self, name):
        if name in self._legacy_exports:
            owner, attribute = self._legacy_exports[name]
            delattr(import_module(owner), attribute)
        else:
            ModuleType.__delattr__(self, name)

    def __dir__(self):
        return sorted(set(ModuleType.__dir__(self)) | self._legacy_exports.keys())


class _ForwardedPackage(_ForwardedModule):
    def __getattr__(self, name):
        implementation = import_module(self._legacy_implementation)
        try:
            return getattr(implementation, name)
        except AttributeError:
            return super().__getattr__(name)

    def __setattr__(self, name, value):
        if name in self._legacy_exports or isinstance(value, ModuleType):
            super().__setattr__(name, value)
        else:
            setattr(import_module(self._legacy_implementation), name, value)

    def __delattr__(self, name):
        if name in self._legacy_exports or name in vars(self):
            super().__delattr__(name)
        else:
            delattr(import_module(self._legacy_implementation), name)

    def __dir__(self):
        implementation = import_module(self._legacy_implementation)
        return sorted(set(super().__dir__()) | set(dir(implementation)))


def redirect(legacy, implementation, exports=None, *, package=False):
    """Retain private attributes and monkeypatches on the implementation object."""
    if package:
        module = sys.modules[legacy]
        module._legacy_implementation = implementation
        module._legacy_exports = exports or {}
        module.__class__ = _ForwardedPackage
    else:
        module = import_module(implementation)
        if exports:
            module._legacy_exports = {**getattr(module, "_legacy_exports", {}), **exports}
            module.__class__ = _ForwardedModule
        sys.modules[legacy] = module
