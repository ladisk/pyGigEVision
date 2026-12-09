Changelog
=========

Version 0.3.1
-------------

- ``bootstrap`` disconnects the client if a step after ``connect()`` fails.
  Previously, the heartbeat kept control privilege on the camera.
- ``GVSPReceiver`` reads GevSCSP again in ``start()`` if the stream source
  port is unknown. Some cameras report 0 until the host writes the stream
  port, so the receiver did not send the firewall packet.

Version 0.3.0
-------------

- Added read-only mode: ``GVCPClient.connect(control=False)`` opens the socket
  without CCP control or heartbeat, and register writes raise ``GVCPError``.
  ``n_retries`` and ``cmd_timeout`` are now public constructor arguments and
  properties.
- Added the read-only property ``GVCPClient.control_lost`` and the optional
  constructor argument ``on_control_lost``. The heartbeat thread calls this
  function once when the camera clears the control bit in ``REG_CCP``. Heartbeat
  network errors do not set ``control_lost``.
- Added the ``GVSPReceiver.packet_size`` property with a setter and a
  read-only ``GVSPReceiver.local_ip`` property. Drivers can now change the
  packet size and read the bound address without private attributes.
  ``local_ip`` now returns the bound address, so it is ``"0.0.0.0"`` and not
  an empty string when the receiver binds to all interfaces.
  Assignment to ``local_ip`` now raises ``AttributeError``.
- Added ``GVSPReceiver.stats``, a snapshot of the stream counters as a frozen
  ``StreamStats``. It counts packets, emitted, complete, incomplete, dropped,
  timed-out and lost frames, resend packets, and the time of the last packet.
  Added ``GVSPReceiver.reset_stats()`` to zero all counters.

Version 0.2.3
-------------

- Raised the frame size limit in ``GVSPReceiver`` from 2048x2048 to 2448x2048
  pixels (5 MP). The limit is now a single module constant,
  ``pyGigEVision.gvsp._MAX_PIXELS``. Thanks to @jacob-amodo.
- ``GVSPReceiver`` now sends a one-byte dummy packet from the stream socket to
  the camera's stream source port (GevSCSP, register 0x0D1C, read through
  ``gvcp_client`` unless ``camera_port`` is given), so that stateful host
  firewalls (macOS, Windows group-policy firewalls) treat the incoming stream
  as a reply to an outgoing flow, like Basler pylon's firewall traversal. The
  packet is sent on creation, on ``start()`` and every 10 s; it is skipped if
  the camera address or port is unknown, the register is unreadable or the
  send fails. On Windows, an ICMP port-unreachable answer no longer ends the
  receive loop (``ConnectionResetError`` is ignored). Thanks to @jacob-amodo
  for the original fix.

Version 0.2.2
-------------

- Added ``GVSPReceiver.flush()`` to discard residual state from a prior stream
  session: it drops any assembled frames still on the output queue, clears
  partially assembled frame buffers, and drains unread datagrams from the OS
  socket receive buffer, returning the number of queued frames dropped. GVSP
  block ids restart at 1 each session, so a frame left over from a previous
  session (e.g. queued while the receiver thread was behind under host load)
  would otherwise be read first on the next session and misattributed. Call it
  at a session boundary with the receiver thread stopped, then ``start()``.

Version 0.2.1
-------------

- First release published to PyPI. Identical in content to 0.2.0, which
  was tagged but not published because the release pipeline was not yet
  configured.

Version 0.2.0
-------------

- ``GVCPClient.discover()`` now sweeps every host network interface (via
  psutil), sending global and per-subnet broadcasts, so cameras on secondary
  NICs and USB-to-GigE adapters are found by default.
- Discovery results now include the camera ``mac``.
- Added ``GVCPClient.force_ip()`` to assign an IP to a camera by MAC
  (GVCP FORCEIP), for re-homing wrong-subnet cameras.
- ``psutil`` is now a required dependency.
- Discovery results now include ``interface_ip``, the host interface the
  camera replied on, so vendor drivers can bind the correct local interface
  when connecting.
- Added ``GVSPReceiver.reset_resend_stats()`` to clear per-stream resend
  counters between downloads.
- ``force_ip()`` is now available as a top-level ``pyGigEVision.force_ip``
  and sweeps all network interfaces by default; accepts an optional
  ``interface_ip`` argument to restrict the sweep to one interface.
- ``pyGigEVision.standard`` is now documented as a public submodule.
- GenICam XML download now accepts bare-hex ``FIRST_URL`` fields emitted by
  some cameras (previously raised an error); READMEM reads are 4-byte aligned
  per the GigE Vision spec.
- GVSP frames returned by the receiver are now always writable (previously
  some assembled frames were read-only).
- Frame metadata now includes a ``complete`` flag indicating whether all
  expected packets arrived for that frame.
- Added a ``py.typed`` marker (PEP 561) so downstream type checkers consume
  the inline type annotations directly.
- CI now gates the PyPI publish workflow on tests passing and adds a
  Sphinx ``-W`` docs-build check.

Version 0.1.1
-------------

- Adopt sdypy package template conventions: flat layout, hatchling
  build, sphinx_book_theme docs on ReadTheDocs, manual changelog,
  version-sync release script.
- Add full Sphinx documentation with API reference at
  https://pygigevision.readthedocs.io.
- Add three vendor-neutral examples in ``examples/``: discover,
  bootstrap and XML download, grab one frame.
- Add ``CONTRIBUTING.rst`` and this changelog.
- Switch CI lint from flake8 to ruff (strict superset, includes
  formatter).
- Add Windows to the CI test matrix alongside Ubuntu (the protocol
  library's primary user platform).
- Polish: NumPy-style docstrings and complete type hints across the
  public surface.
- No public API changes; consumers of ``pyGigEVision 0.1.0`` continue
  to work unchanged.

Version 0.1.0
-------------

- Initial release. Pure-Python implementation of the GigE Vision
  protocol layer: GVCP control client, GVSP streaming receiver,
  GigE Vision standard register constants, GenICam XML download
  helper, optional ``bootstrap()`` convenience.
- 52 unit tests passing across Python 3.10–3.13 on Ubuntu and Windows.
- Tag-only private release; not published to PyPI.
