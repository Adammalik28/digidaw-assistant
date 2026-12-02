"""Global hotkeys that work from any app (talk / interrupt Digidaw, show the HUD) via Hyprland binds."""
import sys
import hotkeys_linux as _impl

sys.modules[__name__] = _impl
