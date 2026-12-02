"""TiinyMeshRouter - the routing table and the CLIs that read it.

Installable::

    pip install tiiny-mesh-router

and then::

    tiiny-route --all             # what the router would pick, per tier
    tiiny-ctl devices             # what each Tiiny is running right now

This package holds the parts of the router that stand on their own: the
tier table, the thinking policy, and the two command line tools. The
delegation plugin that uses the same table inside Hermes is a Hermes
plugin and ships with Hermes, not from a wheel.
"""

__version__ = "2.1.0"
