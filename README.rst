secop-checker
=============

A library and command-line application to check SECoP descriptive data
against the standard and other declared machine-readable schemata.

Systems spread over several nodes
---------------------------------

A SEC node can declare only the part of a system that it provides (draft
RFC-110).  Checking such a node alone therefore reports required roles it does
not have as warnings; with ``--strict`` they are errors.

To check the systems as a whole, pass all their nodes::

    secop-check node1:10767 node2:10767 node3.json

Each node is checked by itself, then the systems of the nodes are assembled:
top-level systems with the same name are one, and are merged from there down by
role name.  The outcome of each is one of

- *invalid*: the parts contradict each other (two nodes provide one role,
  different schemas, a missing target, ...), or one violates its schema
- *unverified*: the parts fit together, but the schema is not known
- *incomplete*: valid, but no node provides some of the required roles
- *complete*

With ``--json``, each is printed as an object ``{"assembled": {...}}``.  From
Python, use ``secop_check.distributed.DistributedChecker``.
