from tools import get_sentry_error

# Call the tool directly, the same way the agent will.
print(get_sentry_error.invoke({}))