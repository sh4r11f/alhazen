"""The rig's side of an Experiment Platform: the library protocol, bundles and sources.

The platform server itself (catalogue, accounts, machines, the AI assistant and the web app)
is the separate ``alhazen-platform`` package. These modules are what a rig needs to talk to
one: ``alhazen library``, ``alhazen machine agent``, rig sync and upload servers use them, and
they import nothing that runs or presents an experiment.
"""
