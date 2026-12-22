from setuptools import Extension, setup


setup(
    ext_modules=[
        Extension(
            "pulse._preview_bridge",
            sources=["pulse/_preview_bridge.c"],
        )
    ]
)
