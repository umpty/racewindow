<img src=".github/logo.svg" width="72" height="72" alt="">

# racewindow

Tests in your own pipeline whether an action that may happen once can happen twice when requests arrive together.

Not released yet.

## Install and update

```sh
uv tool install git+https://github.com/umpty/racewindow@release
uv tool upgrade racewindow
```

As a library: `uv add git+https://github.com/umpty/racewindow --branch release`, and `uv lock --upgrade-package racewindow` to update.

## Usage

```sh
racewindow world
```

```python
from racewindow import greet

greet("world")
```

## Development

```sh
make check
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
