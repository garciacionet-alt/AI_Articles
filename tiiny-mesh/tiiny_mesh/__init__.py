"""TiinyMesh - an OpenAI-compatible gateway across a local Tiiny fleet.

Installable::

    pip install tiiny-mesh

and then::

    tiiny-mesh --check          # validate the config
    tiiny-mesh                  # start the gateway
    tiiny-mesh-doctor           # what this machine can actually reach
    tiiny-reserve --list        # who has which Tiiny, and for how long

The package is the same code the repository ships in ``tiiny-mesh/src``,
laid out so that ``pip install`` works: the modules import each other
relatively here, and by bare name in the flat tree, so both layouts run.
"""

__version__ = "0.2.0"
