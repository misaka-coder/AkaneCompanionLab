"""One bounded gesture on a validated handle, entirely on the Playwright owner thread."""
from contextlib import ExitStack
from time import monotonic


def timed_press(page, handle, key, hold_ms, tap_key, cancelled):
    def check_cancelled():
        if cancelled():
            raise RuntimeError("timed_press_cancelled")

    def wait_until(deadline):
        while True:
            check_cancelled()
            remaining_ms = (deadline - monotonic()) * 1000
            if remaining_ms <= 0:
                return
            page.wait_for_timeout(min(50, remaining_ms))

    def check_target():
        # Includes implicit body focus and shadow roots. An inactive iframe can
        # retain its own activeElement even after another frame takes focus.
        if not handle.evaluate("el => el.isConnected && el.ownerDocument.hasFocus() && el.getRootNode().activeElement === el && !el.shadowRoot?.activeElement"):
            raise RuntimeError("timed_press_focus_changed")

    release_failed = False

    def release(name):
        nonlocal release_failed
        try:
            page.keyboard.up(name)
        except BaseException:
            release_failed = True
            raise

    check_cancelled()
    handle.focus()
    check_target()
    try:
        with ExitStack() as held:
            check_cancelled()
            # Register first: down() can fail after delivery. Nested keys unwind
            # independently in reverse order even when a release itself fails.
            held.callback(release, key)
            page.keyboard.down(key)
            start = monotonic()
            if tap_key:
                wait_until(start + hold_ms / 2000)
                check_target()
                check_cancelled()
                with ExitStack() as tap:
                    tap.callback(release, tap_key)
                    page.keyboard.down(tap_key)
            wait_until(start + hold_ms / 1000)
            check_target()
    finally:
        if release_failed and not page.is_closed():
            # Do not reuse a managed page with uncertain native keyboard state.
            page.close()
