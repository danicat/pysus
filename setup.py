from setuptools import Extension, setup

setup(
    ext_modules=[
        Extension(
            name="datasus",
            sources=["datasus/decompress.c", "datasus/blast.c"],
            depends=["datasus/blast.h"],
            language="c",
        ),
    ],
)
