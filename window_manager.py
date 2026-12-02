"""Window management skills: switch to, minimize, maximize, snap and gracefully close windows via Hyprland."""
import sys
import window_manager_linux as _impl

sys.modules[__name__] = _impl
