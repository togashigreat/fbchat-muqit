Installation
============

Requirements
------------

- Python 3.10 or higher
- pip (or uv)
- A Facebook account and a JSON export of its browser cookies
- For E2EE: the native ``xeddsa``/``libxeddsa`` library (normally installed
  automatically as a prebuilt wheel — see below)

Installing fbchat-muqit
-----------------------

Using pip
~~~~~~~~~

.. code-block:: bash

   pip install fbchat-muqit

For the latest development version:

.. code-block:: bash

   pip install git+https://github.com/togashigreat/fbchat-muqit.git

Using uv
~~~~~~~~

.. code-block:: bash

   uv pip install fbchat-muqit

E2EE native dependency (``xeddsa`` / ``libxeddsa``)
---------------------------------------------------

E2EE uses the `XEdDSA <https://pypi.org/project/XEdDSA/>`_ Python package,
which binds to the native ``libxeddsa`` and ``libsodium`` libraries. XEdDSA
1.2.0 publishes prebuilt wheels for:

- Windows x86-64 (CPython 3.10–3.14)
- macOS x86-64 and arm64 (CPython 3.10–3.14; the 1.2.0 arm64 wheel requires
  macOS 15 or newer)
- Linux x86-64 and aarch64 (glibc/manylinux, CPython 3.10–3.14)

On those platforms ``pip install fbchat-muqit`` normally selects a matching
wheel and **no separate libxeddsa installation is required**. If no wheel
matches your platform/interpreter (for example musl-based Linux, an
unsupported architecture, an older macOS arm64 release, or when installing
with ``--no-binary``), pip builds XEdDSA from source. That requires the Python
development headers, a C compiler, ``libxeddsa>=2,<3`` and ``libsodium``.

Use the platform notes below when a wheel is unavailable or when you want to
force a local source build.

Windows
~~~~~~~

Use a 64-bit CPython 3.10–3.14 interpreter. A virtual environment is
recommended; prebuilt wheels mean no extra native installation step is
normally needed:

.. code-block:: bat

   py -m venv venv
   venv\Scripts\activate
   pip install fbchat-muqit

If pip has to build XEdDSA from source on Windows, install CMake, libsodium
headers/libraries and a compiler toolchain (Visual Studio or MinGW), then
install fbchat-muqit again.

macOS
~~~~~

Prebuilt wheels usually cover current 64-bit CPython versions. If pip falls
back to building XEdDSA from source (for example on an older macOS arm64
version without a matching wheel), install the Xcode command-line tools,
Homebrew packages and libxeddsa first:

.. code-block:: bash

   xcode-select --install
   brew install libsodium cmake

   git clone https://github.com/Syndace/libxeddsa.git
   cd libxeddsa

   cmake -B build -DCMAKE_INSTALL_PREFIX=$(brew --prefix) -DCMAKE_PREFIX_PATH=$(brew --prefix) -DCMAKE_BUILD_TYPE=Release
   cmake --build build -j$(sysctl -n hw.ncpu)
   cmake --install build

   export LIBRARY_PATH="$(brew --prefix)/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"

   cd ..
   python3 -m venv venv
   source venv/bin/activate

   pip install fbchat-muqit

The ``LIBRARY_PATH`` export helps the linker find Homebrew's ``libxeddsa``
and ``libsodium`` when building the Python extension, especially on Apple
Silicon where Homebrew lives under ``/opt/homebrew``.

Debian/Ubuntu
~~~~~~~~~~~~~

On glibc-based Debian/Ubuntu x86-64 or aarch64 with CPython 3.10–3.14, pip
normally installs the prebuilt wheel. If pip builds XEdDSA from source, first
install the compiler, Python development files, CMake, libsodium and
libxeddsa development packages:

.. code-block:: bash

   sudo apt update
   sudo apt install python3-venv python3-dev build-essential cmake libsodium-dev libxeddsa-dev

   python3 -m venv venv
   source venv/bin/activate

   pip install fbchat-muqit

If your Debian/Ubuntu release does not provide ``libxeddsa-dev``, build
libxeddsa from source instead:

.. code-block:: bash

   sudo apt install git python3-venv python3-dev build-essential cmake libsodium-dev

   git clone https://github.com/Syndace/libxeddsa.git
   cd libxeddsa
   cmake -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local
   cmake --build build -j$(nproc)
   sudo cmake --install build
   sudo ldconfig

   cd ..
   python3 -m venv venv
   source venv/bin/activate

   pip install fbchat-muqit

Termux
~~~~~~

``libxeddsa`` is not available in the Termux repositories, so build it from
source before installing fbchat-muqit. Install the build prerequisites and
``libsodium`` **before** configuring libxeddsa:

.. code-block:: bash

   pkg install libsodium cmake make clang pkg-config git

   git clone https://github.com/Syndace/libxeddsa.git
   cd libxeddsa
   mkdir build && cd build

   cmake .. \
      -DCMAKE_INSTALL_PREFIX=$PREFIX \
      -DCMAKE_INSTALL_LIBDIR=lib \
      -DCMAKE_BUILD_TYPE=Release

   make -j$(nproc)
   make install

   cd ../..
   pip install fbchat-muqit

If you use a virtual environment, create and activate it before the final
``pip install`` step.

Verifying installation
----------------------

Check both the Python package and the native XEdDSA binding:

.. code-block:: python

   import fbchat_muqit
   import xeddsa

   print(fbchat_muqit.__version__)
   print(xeddsa.__version__)

Next steps
----------

- :doc:`quickstart` — cookie authentication and your first bot.
- :doc:`guides/e2ee-device-store` — where encrypted device state is stored
  and how to configure it.
- :doc:`examples` — complete usage patterns.
