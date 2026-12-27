# DATASUS library for Python

A library to open DATASUS files (*.dbc) in Python.

***IMPORTANT***: this project is still in an experimental state. Use it at your own risk. Actually, even after it matures, you still will have to use it at your own risk :) (see [LICENSE](LICENSE) for details)

## Usage notes

Since this is a development version, install the package directly from this repository (requires Python 3.14+ and a C compiler):

```sh
uv pip install .
```

Or with standard `pip`:

```sh
pip install .
```

### Reading a *.dbc file to a Pandas DataFrame

```python
from datasus import read_dbc
import pandas as pd

df = pd.DataFrame(read_dbc("my-file.dbc"))
```

### Decompressing *.dbc files to *.dbf

You can decompress a *.dbc file from Python by importing `decompress`:

```sh
$ python3
>>> from datasus import decompress
>>> decompress("file.dbc", "file.dbf")
```

Or run the helper script from the command line:

```sh
$ dbc2dbf.py input-file.dbc output-file.dbf
```

## Contact

For support, kudos and complaints drop me an e-mail at daniela.petruzalek@gmail.com. Or Twitter @danicat83, at least until Elon burns the place to the ground.

## I don't like Python (why???)

If you don't like Python and prefer R instead, see my other project [read.dbc](https://github.com/danicat/read.dbc).

---

## Disclaimer

This is not an officially supported Google product.
