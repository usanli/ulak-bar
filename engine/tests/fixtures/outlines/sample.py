"""Sample module."""

import os


def main(argv):
    return os.getcwd() if argv else ""


async def fetch(url):
    return url


class App:
    def run(self):
        pass

    async def stop(self):
        pass


x = "def not_a_def"
