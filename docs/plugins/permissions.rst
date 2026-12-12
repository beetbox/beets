Permissions Plugin
==================

The ``permissions`` plugin allows you to set file permissions for imported music
files and its directories.

To use the ``permissions`` plugin, enable it in your configuration (see
:ref:`using-plugins`). Permissions will be adjusted automatically on import.

Configuration
-------------

To configure the plugin, make an ``permissions:`` section in your configuration
file. The ``file`` config value therein uses **octal modes** to specify the
desired permissions. The default flags for files are octal 644 and 755 for
directories.

Here's an example:

::

    permissions:
        file: 644
        dir: 755

The plugin sets permissions on imported music files, the directories between
them and the library directory, and album art files. Directories outside the
library directory are not changed.

If the plugin cannot set the configured permissions, for example on a network
share that does not support changing modes, it logs a warning such as
``could not set permissions on`` followed by the path, and continues. The file
itself is still imported and is not removed or left in a broken state. To avoid
the warning, either configure permissions that the filesystem accepts or disable
the plugin for that library.
