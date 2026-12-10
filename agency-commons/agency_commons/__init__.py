"""Agency Commons - an OpenAI-compatible gateway across local and cloud AI.

Installable::

    pip install agency-commons

and then::

    agency-commons --check          # validate the config
    agency-commons                  # start the gateway
    agency-commons-doctor           # what this machine can actually reach
    agency-commons-reserve --list   # who has which device, and for how long

The package is the same code the repository ships in ``agency-commons/src``,
laid out so that ``pip install`` works: the modules import each other
relatively here, and by bare name in the flat tree, so both layouts run.
"""

__version__ = "0.5.0"
