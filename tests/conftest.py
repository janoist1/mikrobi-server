from hypothesis import settings

pytest_plugins = ("pytester",)

settings.register_profile(
    "mikrobi",
    parent=settings.get_profile("default"),
    max_examples=200,
    derandomize=True,
    database=None,
    deadline=500,
    suppress_health_check=(),
    print_blob=False,
)
