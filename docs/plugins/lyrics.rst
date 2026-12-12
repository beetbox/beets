Lyrics Plugin
=============

The ``lyrics`` plugin fetches and stores song lyrics from databases on the Web.
Namely, the current version of the plugin uses Genius.com_, Tekstowo.pl_,
LRCLIB_, lrcmux_ and, optionally, the Google Custom Search API.

.. _genius.com: https://genius.com/

.. _lrclib: https://lrclib.net/

.. _lrcmux: https://lrcmux.dev/

.. _tekstowo.pl: https://www.tekstowo.pl/

Install
-------

Firstly, enable ``lyrics`` plugin in your configuration (see
:ref:`using-plugins`). Then, install ``beets`` with ``lyrics`` extra

.. code-block:: bash

    pip install "beets[lyrics]"

Fetch Lyrics During Import
--------------------------

When importing new files, beets will now fetch lyrics for files that don't
already have them. The lyrics will be stored in the beets database. The plugin
also sets a few useful flexible attributes:

- ``lyrics_backend``: name of the backend that provided the lyrics
- ``lyrics_url``: URL of the page where the lyrics were found
- ``lyrics_instrumental``: whether the backend marked the track as instrumental
- ``lyrics_language``: original language of the lyrics
- ``lyrics_translation_language``: language of the lyrics translation (if
  translation is enabled)

When a backend reports an instrumental track, beets leaves the lyrics text empty
and sets ``lyrics_instrumental`` instead.

If the ``import.write`` config option is on, then the lyrics will also be
written to the files' tags.

Configuration
-------------

To configure the plugin, make a ``lyrics:`` section in your configuration file.
Default configuration:

.. code-block:: yaml

    lyrics:
        auto: yes
        auto_ignore: null
        translate:
            api_key:
            from_languages: []
            to_language:
        dist_thresh: 0.11
        fallback: null
        force: no
        keep_synced: no
        google_API_key: null
        google_engine_ID: 009217259823014548361:lndtuqkycfu
        lrclib:
          url: https://lrclib.net/api
        lrcmux:
          url: https://api.lrcmux.dev
          sources: []
        print: no
        remove_embedded: no
        rest_directory: null
        sources: [lrclib, google, genius, lrcmux]
        synced: no
        write_files: no

The available options are:

- **auto**: Fetch lyrics automatically during import.
- **auto_ignore**: A beets query string of items to skip when fetching lyrics
  during auto import. For example, to skip tracks from Bandcamp or with a Techno
  genre:

  .. code-block:: yaml

      lyrics:
        auto_ignore: |
          data_source:bandcamp
          ,
          genres:techno

  Default: ``null`` (nothing is ignored). See :doc:`/reference/query` for the
  query syntax.

- **translate**:

  - **api_key**: Api key to access your Azure Translator resource. (see
    :ref:`lyrics-translation`)
  - **from_languages**: By default all lyrics with a language other than
    ``translate_to`` are translated. Use a list of language codes to restrict
    them.
  - **to_language**: Language code to translate lyrics to.

- **dist_thresh**: The maximum distance between the artist and title combination
  of the music file and lyrics candidate to consider them a match. Lower values
  will make the plugin more strict, higher values will make it more lenient.
  This does not apply to the ``lrclib`` backend as it matches durations.
- **fallback**: By default, the file will be left unchanged when no lyrics are
  found. Use the empty string ``''`` to reset the lyrics in such a case.
- **force**: By default, beets won't fetch lyrics if the files already have
  ones. To instead always fetch lyrics, set the ``force`` option to ``yes``.
- **keep_synced**: When enabled, tracks that already have synced lyrics are
  skipped even when ``force`` is set. Useful when re-fetching lyrics for a
  library that contains a mix of synced and plain lyrics and you only want to
  fill in the gaps. Default: ``no``.
- **google_API_key**: Your Google API key (to enable the Google Custom Search
  backend).
- **google_engine_ID**: The custom search engine to use. Default: The `beets
  custom search engine`_, which gathers an updated list of sources known to be
  scrapeable.
- **lrclib**:

  - **url**: Base URL of the lrclib_ instance to use. Override this to point at
    a self-hosted instance. Make sure that ``/api`` is at the end of the URL.

- **lrcmux**:

  - **url**: Base URL of the lrcmux_ instance to use. Override this to point at
    a self-hosted instance.
  - **sources**: List of lrcmux provider IDs to restrict the search to, e.g.
    ``[ytmusic, kugou]``. Prefix an entry with ``!`` to exclude that provider
    instead, e.g. ``["!musixmatch"]``. Leave empty (the default) to use all
    providers.

- **print**: Print lyrics to the console.
- **remove_embedded**: Delete the lyrics from a track's tags after its lyrics
  file has been written, so that the lyrics live in one place instead of two.
  Tags which hold lyrics that differ from the ones that were written are kept
  and a warning is logged. Requires ``write_files``. Default: ``no``.
- **rest_directory**: The directory to which reStructuredText_ (ReST) rendered
  lyric documents will be output. See :ref:`rendering-lyrics`.
- **sources**: List of sources to search for lyrics. An asterisk ``*`` expands
  to all available sources. The ``google`` source will be automatically
  deactivated if no ``google_API_key`` is setup. By default, ``musixmatch`` and
  ``tekstowo`` are excluded because they block the beets User-Agent.
- **synced**: Prefer synced lyrics over plain lyrics if a source offers them.
  ``lrclib`` and ``lrcmux`` both provide synced lyrics. Using this option,
  existing synced lyrics are not replaced by newly fetched plain lyrics (even
  when ``force`` is enabled). To allow that replacement, disable ``synced``.
  When synced lyrics are written to an ID3-tagged file (MP3, AIFF, etc.) the
  plugin stores the timestamped data in the ``SYLT`` (synchronized lyrics) frame
  and plain text (without timestamps) in the ``USLT`` (unsynchronized lyrics)
  frame, so players that support only one of the two formats can still show the
  correct lyrics.
- **write_files**: Write the lyrics of each track to a file next to it: synced
  lyrics go into a ``.lrc`` file and plain lyrics into a ``.txt`` one. See
  :ref:`lyrics-files`. Default: ``no``.

.. _beets custom search engine: https://cse.google.com/cse?cx=009217259823014548361:lndtuqkycfu

Fetching Lyrics Manually
------------------------

The ``lyrics`` command provided by this plugin fetches lyrics for items that
match a query (see :doc:`/reference/query`). For example, ``beet lyrics magnetic
fields absolutely cuckoo`` will get the lyrics for the appropriate Magnetic
Fields song, ``beet lyrics magnetic fields`` will get lyrics for all my tracks
by that band, and ``beet lyrics`` will get lyrics for my entire library. The
lyrics will be added to the beets database and, if ``import.write`` is on,
embedded into files' metadata.

The ``-p, --print`` option to the ``lyrics`` command makes it print lyrics out
to the console so you can view the fetched (or previously-stored) lyrics. Use
``--limit`` to cap the matched tracks before fetching lyrics. The short ``-l``
option is already used by ``--local``.

The ``-f, --force`` option forces the command to fetch lyrics, even for tracks
that already have lyrics.

The ``--keep-synced`` option skips tracks that already have synced lyrics,
regardless of the ``force`` flag. This is handy when you want to re-fetch plain
lyrics without touching tracks that already have a synced version. Use
``--no-keep-synced`` to override a ``keep_synced: yes`` configuration for a
single command run.

To look for synced replacements for plain or missing lyrics, set ``synced: yes``
in the plugin configuration and run:

.. code-block:: bash

    beet lyrics --force --keep-synced

This skips tracks whose database lyrics already contain timestamps. It prefers
synced results but can still accept plain lyrics when synced lyrics are not
available. It does not inspect sidecars or SYLT-only tags to decide what to
skip.

Inversely, the ``-l, --local`` option restricts operations to lyrics that are
locally available, which show lyrics faster without using the network at all.

The ``--write-files`` option writes the lyrics of each matched track to a file
next to it, and ``--remove-embedded`` additionally deletes them from the file's
tags. See :ref:`lyrics-files`.

.. _lyrics-files:

Writing Lyrics to Files
-----------------------

Some players support separate lyrics files next to the tracks. Enable the
``write_files`` option, or pass ``--write-files`` to the ``lyrics`` command, to
write one for every matched track with available lyrics. This applies only to
the ``lyrics`` command, not automatic fetching during import.

beets writes a ``.lrc`` file when the lyrics are synced, that is when they carry
``[mm:ss.xx]`` timestamps, and a ``.txt`` file when they are not. That is the
distinction players make between synced and plain lyrics. The file is named
exactly like the audio file and placed in the same directory, because that is
how players find it:

.. code-block:: text

    The Beatles/1962-1966/
    |-- 01 Please Please Me.flac
    `-- 01 Please Please Me.lrc

The database text takes precedence, including any ``original / translation``
text. If it is empty, beets uses embedded lyrics instead, preferring SYLT over
USLT. Only ``SYLT`` frames timed in milliseconds and holding lyrics can be
published, because nothing else has an LRC spelling: a frame which times its
text in MPEG frames, or which holds notes, events or background data, is left in
the tag. beets writes one frame per line, so lyrics which another program timed
per syllable come out as one line per syllable. Existing sidecars with different
content are replaced; writing is atomic, so a failed write does not truncate the
previous file. A sidecar with the other extension is not removed automatically.

To write lyrics that your library already has, without downloading anything,
combine the option with ``--local``:

.. code-block:: bash

    beet lyrics --local --write-files

A file which already contains the same lyrics is left alone, so its modification
time does not change. Files are written as UTF-8 with LF line endings, so any
CRLF or lone carriage return in the stored lyrics becomes LF. Embedded lyrics
can still be removed on these runs.

With ``remove_embedded`` enabled the lyrics are deleted from the track's tags
once its lyrics file has been written, which turns copying into moving. Without
``write_files`` there is no file to move them into, so the option is ignored and
a warning is logged:

.. code-block:: yaml

    lyrics:
        write_files: yes
        remove_embedded: yes

Both the ``lyrics`` tag (``USLT`` on MP3s) and the ID3 ``SYLT`` frames are
cleared, and only these tags: whatever else is on disk stays as it is. Tags
which hold lyrics that differ from the text just written are never deleted ---
the plugin logs a warning instead, so lyrics that exist nowhere else survive.
Clearing deletes every ``SYLT`` frame at once, so all of them have to match the
written text, and a frame which cannot be published, as described above, blocks
the removal of the whole tag.

The database keeps the lyrics, but that copy is a fallback rather than a place
to keep them: reading an item refreshes its ``lyrics`` field from its file, so
``beet update`` clears the field again as soon as the file changed on disk.
Exclude the field to keep the lyrics in the database:

.. code-block:: bash

    beet update --exclude-field lyrics

Keep in mind that commands which rewrite all tags, notably :ref:`write-cmd`, put
the lyrics back into the file; rerun ``beet lyrics --local --write-files
--remove-embedded`` to remove them again.

beets does not keep lyrics files in step with the tracks themselves: moving,
renaming or deleting a track leaves its lyrics file where it is, and importing
never reads a ``.lrc`` or ``.txt`` file into the library. Rerun ``beet lyrics
--local --write-files`` after reorganising the library to write the files next
to the moved tracks, and remove the ones left behind by hand.

.. _rendering-lyrics:

Rendering Lyrics into Other Formats
-----------------------------------

The ``-r directory, --write-rest directory`` option renders all lyrics as
reStructuredText_ (ReST) documents in ``directory``. That directory, in turn,
can be parsed by tools like Sphinx_ to generate HTML, ePUB, or PDF documents.

Minimal ``conf.py`` and ``index.rst`` files are created the first time the
command is run. They are not overwritten on subsequent runs, so you can safely
modify these files to customize the output.

Sphinx supports various builders_, see a few suggestions:

.. admonition:: Build an HTML version

    ::

        sphinx-build -b html <dir> <dir>/html

.. admonition:: Build an ePUB3 formatted file, usable on ebook readers

    ::

        sphinx-build -b epub3 <dir> <dir>/epub

.. admonition:: Build a PDF file, which incidentally also builds a LaTeX file

    ::

        sphinx-build -b latex <dir> <dir>/latex && make -C <dir>/latex all-pdf

.. _builders: https://www.sphinx-doc.org/en/master/usage/builders/index.html

.. _restructuredtext: https://sourceforge.net/projects/docutils/

.. _sphinx: https://www.sphinx-doc.org/en/master/

Activate Google Custom Search
-----------------------------

.. warning::

    Google has closed the Custom Search JSON API to new customers, and existing
    customers must move to another solution by January 1, 2027. If you cannot
    get a ``google_API_key`` to work, use the other sources (such as ``lrclib``)
    instead.

You need to `register for a Google API key
<https://console.cloud.google.com/apis/credentials>`__. Set the
``google_API_key`` configuration option to your key.

Then add ``google`` to the list of sources in your configuration (or use default
list, which includes it as long as you have an API key). If you use default
``google_engine_ID``, we recommend limiting the sources to ``google`` as the
other sources are already included in the Google results.

Optionally, you can `define a custom search engine`_. Get your search engine's
token and use it for your ``google_engine_ID`` configuration option. By default,
beets use a list of sources known to be scrapeable.

Note that the Google custom search API is limited to 100 queries per day. After
that, the lyrics plugin will fall back on other declared data sources.

.. _define a custom search engine: https://programmablesearchengine.google.com/about/

.. _lyrics-translation:

Activate On-the-Fly Translation
-------------------------------

We use Azure to optionally translate your lyrics. To set up the integration,
follow these steps:

1. `Create a Translator resource`_ on Azure.
       Make sure the region of the translator resource is set to Global. You
       will get 401 unauthorized errors if not. The region of the resource group
       does not matter.
2. `Obtain its API key`_.
3. Add the API key to your configuration as ``translate.api_key``.
4. Configure your target language using the ``translate.to_language`` option.

For example, with the following configuration

.. code-block:: yaml

    lyrics:
      translate:
        api_key: YOUR_TRANSLATOR_API_KEY
        to_language: de

You should expect lyrics like this:

::

    Original verse / Ursprünglicher Vers
    Some other verse / Ein anderer Vers

.. _create a translator resource: https://learn.microsoft.com/en-us/azure/ai-services/translator/create-translator-resource

.. _obtain its api key: https://learn.microsoft.com/en-us/python/api/overview/azure/ai-translation-text-readme?view=azure-python&preserve-view=true#get-an-api-key
