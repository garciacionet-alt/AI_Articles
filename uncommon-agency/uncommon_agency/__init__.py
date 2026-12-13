"""Uncommon Agency - an OpenAI-compatible gateway across local and cloud AI.

Installable::

    pip install uncommon-agency

and then::

    uncommon-agency --check          # validate the config
    uncommon-agency                  # start the gateway
    uncommon-agency-doctor           # what this machine can actually reach
    uncommon-agency-reserve --list   # who has which device, and for how long

The package is the same code the repository ships in ``uncommon-agency/src``,
laid out so that ``pip install`` works: the modules import each other
relatively here, and by bare name in the flat tree, so both layouts run.
"""

__version__ = "0.10.23"
