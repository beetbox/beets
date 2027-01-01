Logging
=======

Beets implements a flexible logging solution and ships multiple built-in modes.
You can select a mode from the command line for quick control, or define and
customize modes in the configuration file for more advanced setups.

Use the ``--logging <mode>`` option to select a logging mode for a single
invocation of any beets command. For example, to run the import command in debug
mode, you could do:

.. code-block:: console

    beets --logging debug import music/

.. note::

    The command-line option overrides any logging mode configured in the
    configuration file.

If you want to persist a logging mode across multiple invocations of beets, you
can define a mode in the configuration file. For example, to set the default
logging mode to ``debug``, you could add the following to your configuration
file:

.. code-block:: yaml
    :caption: config.yaml

    logging: debug

.. note::

    An unknown mode is an error. Beets stops and names the mode it could not
    find instead of falling back to the default.

Built-in modes
--------------

Beets ships with several built-in logging modes. The following sections describe
the available modes and show what their output looks like.

The four samples below show one import, seen through each mode: an album in
``~/music/in/endangered`` (Black Sun Empire, *Endangered Species: Part Three*)
together with ``~/music/in/broken``, a folder that holds no readable audio file.
Nothing but the ``--logging`` argument changes between them.

.. conf:: legacy

    Replicates the logging behavior of beets versions prior to 3.0. Messages are emitted
    as plain text with minimal formatting.

    .. code-block:: console

        $ beet --logging legacy import ~/music/in/broken ~/music/in/endangered
        No files imported from /home/user/music/in/broken
        Looking up: /home/user/music/in/endangered
        Tagging Black Sun Empire - Endangered Species: Part Three
        musicbrainz: Found 5 result(s)
        ...
        Candidate: Black Sun Empire - Endangered Species: Part Three (30c5a8b8…) from MusicBrainz
        Success. Distance: 0.37
        Evaluating 5 candidates.
        0 of 4 items replaced

    This is the same import as in the next samples, only without the level and
    logger prefix they add.

.. conf:: verbose

    The default logging mode for ``beets>=v3.0.0``.

    Every record carries its level and logger name, so the origin of a message
    is visible at a glance. This mode covers the key decisions beets makes
    during matching, tagging, and file operations without exposing full internal
    debug information.

    .. code-block:: console

        $ beet --logging verbose import ~/music/in/broken ~/music/in/endangered
        [WARNING] beets: No files imported from /home/user/music/in/broken
        [INFO] beets: Looking up: /home/user/music/in/endangered
        [INFO] beets: Tagging Black Sun Empire - Endangered Species: Part Three
        [INFO] beets.musicbrainz: Found 5 result(s)
        ...
        [INFO] beets: Candidate: Black Sun Empire - Endangered Species: Part Three (30c5a8b8…) from MusicBrainz
        [INFO] beets: Success. Distance: 0.37
        [INFO] beets: Evaluating 5 candidates.
        [INFO] beets: 0 of 4 items replaced

.. conf:: quiet

    Suppresses informational output and only displays warnings and errors.

    Useful for scripts or automated workflows where only warnings and errors should be
    displayed.

    .. code-block:: console

        $ beet --logging quiet import ~/music/in/broken ~/music/in/endangered
        [WARNING] beets: No files imported from /home/user/music/in/broken

    The album import produces no warnings, so this is all that is left of the
    log above.

.. conf:: debug

    Enables verbose diagnostic logging for both core functionality and plugins.

    Each record carries a timestamp, its level, the logger name, and the source
    location that emitted it, making this mode useful for debugging and
    development.

    .. code-block:: console

        $ beet --logging debug import ~/music/in/broken ~/music/in/endangered
        00:05:38.845 [WARNING] beets: No files imported from /home/user/music/in/broken (stages.py:58)
        00:05:38.854 [INFO] beets: Looking up: /home/user/music/in/endangered (stages.py:202)
        00:05:38.854 [INFO] beets: Tagging Black Sun Empire - Endangered Species: Part Three (match.py:403)
        00:05:38.854 [DEBUG] beets: No album ID found. (match.py:259)
        00:05:38.855 [DEBUG] beets: Search terms: Black Sun Empire - Endangered Species: Part Three (match.py:440)
        00:05:38.855 [DEBUG] beets.musicbrainz: Searching for '' with {'release': 'endangered species: part three', 'arid': '89ad4ac3…'} (metadata_plugins.py:425)
        00:05:38.983 [INFO] beets.musicbrainz: Found 5 result(s) (metadata_plugins.py:442)
        00:05:38.984 [DEBUG] beets.musicbrainz: Requesting MusicBrainz release 30c5a8b8… (musicbrainz.py:779)
        00:05:41.172 [DEBUG] beets: Sending event: mb_track_extract (plugins.py:841)
        ...
        00:05:44.541 [INFO] beets: Candidate: Black Sun Empire - Endangered Species: Part Three (30c5a8b8…) from MusicBrainz (match.py:339)
        00:05:44.541 [DEBUG] beets: Computing track assignment... (match.py:62)
        00:05:44.548 [DEBUG] beets: ...done. (match.py:67)
        00:05:44.551 [INFO] beets: Success. Distance: 0.37 (match.py:377)
        00:05:44.580 [INFO] beets: Evaluating 5 candidates. (match.py:452)
        00:05:44.593 [INFO] beets: 0 of 4 items replaced (tasks.py:820)
        00:05:44.600 [DEBUG] beets: Parsed query: AndQuery([NoneQuery('album_id', True)]) (queries.py:50)

    This mode can produce a large volume of output, especially when plugins emit
    detailed diagnostic messages.

Custom modes
------------

.. note::

    This section is for internal use and discussion only right now. Whether to
    keep or remove it can be decided later.

While the built-in modes should cover most use cases, having more control over
the logging configuration can be useful. Beets allows you to define custom
logging modes in the configuration file.

Custom modes use Python's standard logging configuration dictionary. This gives
you full access to handlers, formatters, filters, and logger configuration
options as described in the `Python logging documentation
<https://docs.python.org/3/library/logging.config.html#logging-config-dictschema>`_.

.. code-block:: yaml
    :caption: config.yaml: Example custom logging mode

    logging: my_mode

    logging_modes:
        my_mode:
            version: 1
            formatters:
                detailed:
                    format: "[%(levelname)s] %(name)s: %(message)s"

            handlers:
                console:
                    class: logging.StreamHandler
                    level: DEBUG
                    formatter: detailed
                    stream: ext://sys.stdout

            root:
                level: DEBUG
                handlers: [console]

Logger entries take priority over ``root``, so a mode can raise the level for a
single subsystem and leave everything else at its default. This mode prints
debug output for the MusicBrainz plugin only:

.. code-block:: yaml
    :caption: config.yaml: Debug one plugin, warnings everywhere else

    logging: musicbrainz-debug

    logging_modes:
        musicbrainz-debug:
            version: 1
            formatters:
                plain:
                    format: "%(name)s: %(message)s"

            handlers:
                console:
                    class: logging.StreamHandler
                    formatter: plain
                    stream: ext://sys.stdout

            root:
                level: WARNING
                handlers: [console]

            loggers:
                beets.musicbrainz:
                    level: DEBUG

A logger that is not given its own ``handlers`` propagates its records to the
ones further up, i.e. ending at ``root``.

Logging to a file
~~~~~~~~~~~~~~~~~

The same dictionary can send a full log to a file while keeping the terminal
quiet. This mode writes everything from ``DEBUG`` upwards to
``/home/user/beets.log`` and only warnings to the console:

.. code-block:: yaml
    :caption: config.yaml: Full log on disk, warnings on the terminal

    logging: logfile

    logging_modes:
        logfile:
            version: 1
            formatters:
                plain:
                    format: "%(asctime)s [%(levelname)s] %(name)s: %(message)s"

            handlers:
                console:
                    class: logging.StreamHandler
                    level: WARNING
                    formatter: plain
                logfile:
                    class: logging.handlers.RotatingFileHandler
                    level: DEBUG
                    formatter: plain
                    filename: /home/user/beets.log
                    maxBytes: 10485760
                    backupCount: 3
                    encoding: utf-8

            root:
                level: DEBUG
                handlers: [console, logfile]

Both handlers hang off ``root`` and filter on their own level, so the file gets
every record beets produces while the terminal shows warnings and errors only.
To watch it while a command runs, use a second terminal:

.. code-block:: console

    $ tail -f /home/user/beets.log

.. note::

    Rotation, size and retention are handled by the handler. See
    `RotatingFileHandler
    <https://docs.python.org/3/library/logging.handlers.html#logging.handlers.RotatingFileHandler>`_
    for more information.

Writing log messages
--------------------

Code that writes log messages never needs to concern itself with which mode is
currently active. It asks for a logger, calls a level method such as ``info`` or
``debug``, and the active mode handles the rest: filtering the record, choosing
a format, and sending it somewhere.

Plugin authors
~~~~~~~~~~~~~~

Inside the plugin class, ``self._log`` is already named after the plugin:

.. code-block:: python

    class MyPlugin(BeetsPlugin):
        def process(self, item):
            self._log.info("Matched {.artist} - {.title}", item)
            self._log.debug("Updating tags for {}", item.path)

Helper modules that have no plugin object take a logger of the same name:

.. code-block:: python

    from beets.logging import getLogger

    log = getLogger("beets.myplugin")


    def rank(candidates):
        log.debug("Ranking {} candidates", len(candidates))

Both end up on ``beets.myplugin``, so the name printed by ``verbose`` and
``debug`` is the same either way.

Levels
~~~~~~

Choose the level by how much the message helps in an ordinary run, not by the
mode it should appear in:

.. list-table::
    :header-rows: 1
    :widths: 15 85

    - - Level
      - Content
    - - ``ERROR``
      - Failures that stop what the user asked for: a file that cannot be read
        or written, an unknown command, a configuration value beets rejects.
    - - ``WARNING``
      - Problems the run carries on past: an album with no importable files, an
        item that was skipped, a deprecated option in the configuration.
    - - ``INFO``
      - Decisions the user may want to look up later: what was matched, which
        files were copied, moved or overwritten, and why an item was skipped.
    - - ``DEBUG``
      - Internals that explain how a decision was reached: search queries,
        candidate distances, event dispatch, database lookups.

Print output
~~~~~~~~~~~~

``print`` belongs to the UI layer and stays outside the logging system. Use it
for what the user is meant to read and act on:

- prompts and confirmations
- interactive questions
- progress and the result of a command
- status messages that have to appear immediately

Output written this way is always shown, whatever mode is active. Diagnostics
should go through a logger instead, so that modes can filter and format them.

In other words, the UI layer represents the *communication interface* of beets,
while the logging system represents *diagnostic and operational telemetry*.

What to do with the ``-v`` options?
-----------------------------------

Will remove this section or rewrite it (just for discussion right now).

The ``-v`` flags increase the verbosity of the active logging mode by lowering
the minimum log level. Each additional ``-v`` enables more detailed output while
keeping the configuration of the selected logging mode. The logging mode
continues to control formatting, handlers, and filters; the -v flags only adjust
the minimum log level.

.. list-table::
    :header-rows: 1
    :widths: 15 85

    - - Flag
      - Effect
    - - (none)
      - Uses the default logging level defined by the active logging mode.
    - - ``-v``
      - Increases verbosity by one level (for example from ``ERROR`` to
        ``WARNING``).
    - - ``-vv``
      - Increases verbosity by two levels (for example from ``ERROR`` to
        ``INFO``).
    - - ``-vvv``
      - Increases verbosity by three levels (for example from ``ERROR`` to
        ``DEBUG``).
