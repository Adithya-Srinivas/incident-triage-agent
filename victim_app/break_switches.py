# Break switches: settings that make the app fail on purpose, so we can test the agent.
# They live in memory, so they all go back to off whenever the app restarts.

SWITCHES = {
    "slow_payments": False,          # payment provider takes 8 seconds
    "payment_provider_down": False,  # payment provider returns an error
    "slow_search": False,            # search query takes 3 extra seconds
}


def is_on(name):
    """Return True if this switch is turned on."""
    return SWITCHES[name]


def set_switch(name, on):
    """Turn a switch on or off. Returns False if no switch has that name."""
    if name not in SWITCHES:
        return False
    SWITCHES[name] = on
    return True