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

    Invalid logging modes will be ignored, and beets will fall back to the
    default mode.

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

What about the current ``print`` calls?
---------------------------------------

Will remove this section or rewrite it (just for discussion right now).

``print`` statements should only be used in the ``ui`` layer and are not part of
the logging system.

Unlike log messages, output from the UI layer is always shown regardless of the
active logging mode. This ensures that essential user-facing interaction is
never hidden or filtered by logging configuration.

The UI layer is intended for direct user communication, such as:

- prompts and confirmations
- interactive questions
- critical status messages that require immediate attention
- explicit user-facing feedback during command execution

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
