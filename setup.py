from setuptools import find_packages, setup

with open("README.md", "r", encoding="utf-8") as fh:
    long_description = fh.read()

with open("requirements.txt", "r", encoding="utf-8") as fh:
    requirements = [line.strip() for line in fh if line.strip() and not line.startswith("#")]

# Optional word-segmentation engines for languages without word spaces.
SEGMENTATION_EXTRAS = {
    "zh": ["hanlp>=2.1", "jieba>=0.42.1"],
    "ja": ["sudachipy>=0.6", "sudachidict-core>=20230110", "janome>=0.5"],
    "vi": ["underthesea>=6.7"],
}

setup(
    name="tatoeforge",
    version="0.1.0",
    author="TatoeForge Contributors",
    description="An ETL pipeline for Tatoeba data with multiprocessing support",
    long_description=long_description,
    long_description_content_type="text/markdown",
    url="https://github.com/Fenix-Okami/TatoeForge",
    packages=find_packages(),
    classifiers=[
        "Development Status :: 3 - Alpha",
        "Intended Audience :: Developers",
        "License :: OSI Approved :: Apache Software License",
        "Programming Language :: Python :: 3",
        "Programming Language :: Python :: 3.8",
        "Programming Language :: Python :: 3.9",
        "Programming Language :: Python :: 3.10",
        "Programming Language :: Python :: 3.11",
    ],
    python_requires=">=3.8",
    install_requires=requirements,
    extras_require={
        **SEGMENTATION_EXTRAS,
        "segmentation": [req for reqs in SEGMENTATION_EXTRAS.values() for req in reqs],
    },
    entry_points={
        "console_scripts": [
            "tatoeforge=tatoeforge.cli:main",
        ],
    },
)
