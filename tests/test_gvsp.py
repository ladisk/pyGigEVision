"""Unit tests for GVSP frame assembly.

Tests frame buffer logic and packet parsing without a physical camera.
"""

import socket
import time

import numpy as np
import pytest

from pyGigEVision.gvsp import (
    PIXEL_BPP,
    PIXEL_DTYPE,
    PIXEL_MONO8,
    PIXEL_MONO16,
    GVSPReceiver,
    StreamStats,
    _FrameBuffer,
)


class TestFrameBuffer:
    """Test frame assembly from packets."""

    def test_empty_buffer(self):
        buf = _FrameBuffer(block_id=1)
        assert not buf.is_complete()
        assert buf.assemble() is None

    def _make_buf(self, width, height, pixel_format=PIXEL_MONO16, packet_data_size=1492):
        """Helper: create a FrameBuffer with pre-allocated buffer."""
        buf = _FrameBuffer(block_id=1)
        buf.leader_received = True
        buf.pixel_format = pixel_format
        buf.width = width
        buf.height = height
        buf.setup_buffer(packet_data_size)
        return buf

    def test_assemble_small_frame(self):
        """Assemble a 4x4 Mono16 frame from raw bytes."""
        buf = self._make_buf(4, 4, packet_data_size=32)
        buf.trailer_received = True

        pixels = np.arange(16, dtype=np.uint16)
        buf.write_packet(1, pixels.tobytes())

        frame = buf.assemble()
        assert frame is not None
        assert frame.shape == (4, 4)
        assert frame.dtype == np.uint16
        np.testing.assert_array_equal(frame.ravel(), pixels)

    def test_assemble_with_byteswap(self):
        """Byteswap should reverse byte order of each pixel."""
        buf = self._make_buf(2, 2, packet_data_size=8)

        pixels = np.array([0x0102, 0x0304, 0x0506, 0x0708], dtype=np.uint16)
        buf.write_packet(1, pixels.tobytes())

        frame_no_swap = buf.assemble(byteswap=False)
        frame_swapped = buf.assemble(byteswap=True)

        assert frame_no_swap[0, 0] != frame_swapped[0, 0]
        assert frame_swapped[0, 0] == pixels[0].byteswap()

    def test_assemble_writability_consistent_across_byteswap(self):
        """Both byteswap paths must return a writable array."""
        buf = self._make_buf(2, 2, packet_data_size=8)
        pixels = np.array([0x0102, 0x0304, 0x0506, 0x0708], dtype=np.uint16)
        buf.write_packet(1, pixels.tobytes())

        a = buf.assemble(byteswap=False)
        b = buf.assemble(byteswap=True)
        assert a.flags.writeable is True
        assert b.flags.writeable is True
        assert a.flags.writeable == b.flags.writeable

    def test_assemble_mono8(self):
        """Assemble Mono8 frame."""
        buf = self._make_buf(4, 2, pixel_format=PIXEL_MONO8, packet_data_size=8)

        pixels = np.arange(8, dtype=np.uint8)
        buf.write_packet(1, pixels.tobytes())

        frame = buf.assemble()
        assert frame.shape == (2, 4)
        assert frame.dtype == np.uint8

    def test_missing_packets_padded(self):
        """Missing data should be zero-padded."""
        # 4x4 Mono16 = 32 bytes, split into 2 packets of 16 bytes
        buf = self._make_buf(4, 4, packet_data_size=16)
        buf.trailer_received = True

        half = np.ones(8, dtype=np.uint16) * 42
        buf.write_packet(1, half.tobytes())
        # packet 2 is missing

        frame = buf.assemble()
        assert frame is not None
        assert frame.shape == (4, 4)
        assert frame.ravel()[0] == 42
        assert frame.ravel()[8] == 0  # zero-padded

    def test_multi_packet_ordering(self):
        """Packets written out of order are placed at correct offsets."""
        # 4x2 Mono16 = 16 bytes, split into 2 packets of 8 bytes
        buf = self._make_buf(4, 2, packet_data_size=8)

        part1 = np.array([1, 2, 3, 4], dtype=np.uint16)
        part2 = np.array([5, 6, 7, 8], dtype=np.uint16)

        # Insert out of order
        buf.write_packet(2, part2.tobytes())
        buf.write_packet(1, part1.tobytes())

        frame = buf.assemble()
        np.testing.assert_array_equal(frame.ravel(), [1, 2, 3, 4, 5, 6, 7, 8])

    def test_is_complete(self):
        buf = self._make_buf(4, 2, packet_data_size=8)
        # 16 bytes / 8 = 2 expected packets
        assert not buf.is_complete()

        buf.trailer_received = True
        assert not buf.is_complete()

        buf.write_packet(1, b"\x00" * 8)
        assert not buf.is_complete()

        buf.write_packet(2, b"\x00" * 8)
        assert buf.is_complete()


class TestContiguousRanges:
    """Test packet ID range grouping for resend requests."""

    def test_empty(self):
        assert GVSPReceiver._contiguous_ranges([]) == []

    def test_single(self):
        assert GVSPReceiver._contiguous_ranges([5]) == [(5, 5)]

    def test_contiguous(self):
        assert GVSPReceiver._contiguous_ranges([1, 2, 3]) == [(1, 3)]

    def test_gaps(self):
        assert GVSPReceiver._contiguous_ranges([1, 2, 5, 6, 7, 10]) == [(1, 2), (5, 7), (10, 10)]

    def test_all_separate(self):
        assert GVSPReceiver._contiguous_ranges([1, 3, 5]) == [(1, 1), (3, 3), (5, 5)]


class TestReceiveLoopThrottle:
    """The per-packet gap check must be throttled to sustain line rate."""

    def test_gap_check_throttled_under_packet_flood(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        rx._sock.close()  # drop the real bound socket; drive the loop with a fake

        calls = {"n": 0}

        def count():
            calls["n"] += 1

        rx._check_gaps_and_timeouts = count

        # 300 well-formed but inert packets (unknown packet type -> no handler
        # is invoked), then stop the loop via a single socket timeout.
        packets = [b"\x00" * 40 for _ in range(300)]

        class _FakeSock:
            def recvfrom(self, _n):
                if packets:
                    return packets.pop(0), ("127.0.0.1", 1)
                rx._stop_event.set()
                raise TimeoutError

            def close(self):
                pass

        rx._sock = _FakeSock()
        rx._receive_loop()

        # Throttled: ~300//128 = 2 checks from packets (+1 from the final
        # timeout). Without throttling this would be ~301.
        assert calls["n"] <= 5


class TestFrameLifecycle:
    """Completed frames must not accumulate in _frame_buffers."""

    def test_completed_frame_freed_after_emit(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            rx._packet_data_size = 8
            buf = _FrameBuffer(7)
            buf.leader_received = True
            buf.pixel_format = PIXEL_MONO16
            buf.width, buf.height = 4, 2  # 16 bytes -> 2 packets of 8
            buf.setup_buffer(8)
            buf.write_packet(1, b"\x00" * 8)
            buf.write_packet(2, b"\x00" * 8)
            rx._frame_buffers[7] = buf

            rx._handle_trailer(7, b"")

            assert 7 not in rx._frame_buffers  # freed on emit
            assert rx._frame_queue.qsize() == 1  # frame emitted
        finally:
            rx.close()


class TestFrameComplete:
    """The emitted metadata exposes a ``complete`` flag."""

    def _drive_frame(self, missing_second_packet):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            rx._packet_data_size = 8
            buf = _FrameBuffer(11)
            buf.leader_received = True
            buf.pixel_format = PIXEL_MONO16
            buf.width, buf.height = 4, 2  # 16 bytes -> 2 packets of 8
            buf.setup_buffer(8)
            buf.write_packet(1, b"\x00" * 8)
            if not missing_second_packet:
                buf.write_packet(2, b"\x00" * 8)
            rx._frame_buffers[11] = buf

            rx._handle_trailer(11, b"")
            _frame, info = rx._frame_queue.get_nowait()
            return info
        finally:
            rx.close()

    def test_complete_true_for_full_frame(self):
        info = self._drive_frame(missing_second_packet=False)
        assert info["missing_packets"] == 0
        assert info["complete"] is True

    def test_complete_false_for_partial_frame(self):
        info = self._drive_frame(missing_second_packet=True)
        assert info["missing_packets"] == 1
        assert info["complete"] is False


class TestResendStats:
    """Resend recovery accounting and per-download reset."""

    def test_recovered_counts_requested_packets_that_arrived(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            rx._packet_data_size = 8
            buf = _FrameBuffer(9)
            buf.leader_received = True
            buf.pixel_format = PIXEL_MONO16
            buf.width, buf.height = 4, 2  # 2 packets
            buf.setup_buffer(8)
            # packet 1 was resend-requested and then arrived (recovered);
            # packet 2 arrived normally.
            buf._resend_requested = {1}
            buf.write_packet(1, b"\x00" * 8)
            buf.write_packet(2, b"\x00" * 8)
            rx._frame_buffers[9] = buf

            rx._handle_trailer(9, b"")

            assert rx._resend_stats["recovered"] == 1
        finally:
            rx.close()

    def test_reset_resend_stats_zeroes_counters(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            rx._resend_stats["requested"] = 5
            rx._resend_stats["recovered"] = 2
            rx._resend_stats["failed"] = 1

            rx.reset_resend_stats()

            assert rx._resend_stats == {"requested": 0, "recovered": 0, "failed": 0}
        finally:
            rx.close()


def _make_buf(rx, block_id, *, packets=(1, 2), leader=True):
    rx._packet_data_size = 8
    buf = _FrameBuffer(block_id)
    buf.leader_received = leader
    buf.pixel_format = PIXEL_MONO16
    buf.width, buf.height = 4, 2  # 2 packets of 8
    buf.setup_buffer(8)
    for p in packets:
        buf.write_packet(p, b"\x00" * 8)
    rx._frame_buffers[block_id] = buf
    return buf


class TestStreamStats:
    """Public stream statistics and reset_stats()."""

    @pytest.fixture
    def rx(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        yield rx
        rx.close()

    def test_initial_snapshot_is_zero_and_frozen(self, rx):
        s = rx.stats
        assert isinstance(s, StreamStats)
        assert s == StreamStats()
        assert s.last_packet_time is None
        with pytest.raises(AttributeError):
            s.packets_received = 1

    def test_packets_received_and_last_packet_time(self, rx):
        rx._sock.sendto(b"\x00" * 40, ("127.0.0.1", rx.port))
        rx._sock.sendto(b"\x00" * 4, ("127.0.0.1", rx.port))  # too short
        rx.start()
        deadline = time.monotonic() + 2.0
        while rx.stats.packets_received < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.1)
        rx.stop()
        s = rx.stats
        assert s.packets_received == 1
        assert s.last_packet_time is not None
        assert s.last_packet_time <= time.monotonic()

    def test_complete_frame(self, rx):
        _make_buf(rx, 1)
        rx._handle_trailer(1, b"")
        s = rx.stats
        assert (s.frames_emitted, s.frames_complete, s.frames_incomplete) == (1, 1, 0)

    def test_incomplete_frame(self, rx):
        _make_buf(rx, 1, packets=(1,))
        rx._handle_trailer(1, b"")
        s = rx.stats
        assert (s.frames_emitted, s.frames_complete, s.frames_incomplete) == (1, 0, 1)
        assert s.resend_failed == 1

    def test_unassemblable_buffer_not_emitted(self, rx):
        rx._frame_buffers[3] = _FrameBuffer(3)  # no leader, no data
        rx._handle_trailer(3, b"")
        assert rx.stats.frames_emitted == 0

    def test_queue_full_drop_counted(self):
        rx = GVSPReceiver(local_ip="127.0.0.1", max_queue=1)
        try:
            _make_buf(rx, 1)
            rx._handle_trailer(1, b"")
            assert rx.stats.frames_dropped_queue_full == 0
            _make_buf(rx, 2)
            rx._handle_trailer(2, b"")
            s = rx.stats
            assert s.frames_dropped_queue_full == 1
            assert s.frames_emitted == 2
        finally:
            rx.close()

    def test_timed_out_only_with_leader(self, rx):
        with_leader = _make_buf(rx, 1, packets=(), leader=True)
        no_leader = _FrameBuffer(2)
        rx._frame_buffers[2] = no_leader
        rx.resend_enabled = False
        old = time.monotonic() - 100.0
        for b in (with_leader, no_leader):
            b.created_at = old
            b.last_packet_at = time.monotonic()  # recent: no retention emit
        rx._check_gaps_and_timeouts()
        assert rx._frame_buffers == {}
        assert rx.stats.frames_timed_out == 1
        assert rx.stats.frames_emitted == 0

    def test_eviction_at_buffer_cap(self, rx):
        for i in range(rx._MAX_CONCURRENT_FRAMES):
            rx._frame_buffers[i + 1000] = _FrameBuffer(i + 1000)
        rx._handle_data(5, 1, b"\x00" * 8)
        assert rx.stats.frames_evicted == 1
        assert len(rx._frame_buffers) == rx._MAX_CONCURRENT_FRAMES

    def test_resend_counters_in_snapshot(self, rx):
        rx._resend_stats.update(requested=5, recovered=2, failed=1)
        s = rx.stats
        assert (s.resend_requested, s.resend_recovered, s.resend_failed) == (5, 2, 1)

    def test_recovered_counted_in_snapshot(self, rx):
        buf = _make_buf(rx, 9)
        buf._resend_requested = {1}
        rx._handle_trailer(9, b"")
        assert rx.stats.resend_recovered == 1

    def test_reset_stats_zeroes_everything(self, rx):
        _make_buf(rx, 1, packets=(1,))
        rx._handle_trailer(1, b"")
        rx._counters.packets_received = 7
        rx._counters.last_packet_time = 1.0
        rx._resend_stats.update(requested=5, recovered=2, failed=1)
        old = rx.stats
        rx.reset_stats()
        assert rx.stats == StreamStats()
        assert old.packets_received == 7  # old snapshot unchanged

    def test_reset_resend_stats_keeps_other_counters(self, rx):
        rx._counters.packets_received = 7
        rx._resend_stats["requested"] = 3
        rx.reset_resend_stats()
        s = rx.stats
        assert s.packets_received == 7
        assert s.resend_requested == 0

    @staticmethod
    def _leader(rx, bid, extended=False):
        rx._track_block_id(bid, extended)

    def test_gap_tracking_counts_skipped_ids(self, rx):
        for bid in (1, 2, 5, 6):
            self._leader(rx, bid)
        assert rx.stats.frames_lost == 2

    def test_gap_tracking_ignores_duplicate(self, rx):
        for bid in (10, 11, 11, 12):
            self._leader(rx, bid)
        assert rx.stats.frames_lost == 0

    def test_gap_tracking_restart_not_counted(self, rx):
        for bid in (5000, 5001, 1, 2):
            self._leader(rx, bid)
        assert rx.stats.frames_lost == 0

    def test_gap_tracking_wraps_and_skips_zero(self, rx):
        for bid in (65534, 65535, 1, 2):
            self._leader(rx, bid)
        assert rx.stats.frames_lost == 0
        self._leader(rx, 4)  # id 3 skipped
        assert rx.stats.frames_lost == 1

    def test_gap_tracking_extended_ids(self, rx):
        for bid in (1, 2, 70000, 70001):
            self._leader(rx, bid, extended=True)
        assert rx.stats.frames_lost == 69997
        self._leader(rx, 1, extended=True)  # restart
        assert rx.stats.frames_lost == 69997

    def test_gap_tracking_via_parsed_leaders(self, rx):
        import struct

        def leader(bid):
            return struct.pack(">HHBBH", 0, bid, 0x01, 0, 0) + b"\x00" * 36

        for bid in (1, 3):
            rx._parse_packet(leader(bid))
        assert rx.stats.frames_lost == 1

    def test_flush_and_start_reset_tracker_not_counters(self, rx):
        for bid in (1, 5):
            self._leader(rx, bid)
        rx.flush()
        assert rx._last_block_id is None
        self._leader(rx, 1)
        assert rx.stats.frames_lost == 3

        rx._last_block_id = 9
        rx.start()
        rx.stop()
        assert rx._last_block_id is None


class TestFlush:
    """flush() must discard residue so a new stream session starts clean.

    A GVSP block id restarts at 1 each stream session; a frame left over from
    a previous session (assembled-but-unconsumed, or unread in the OS socket
    buffer) would be read first on the next session and mapped to the wrong
    position. Neither stop() nor start() drains the queue/socket, so a dedicated
    flush is needed at the session boundary.
    """

    def test_flush_drops_queued_frames_and_socket_backlog(self):
        import socket

        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            # An assembled frame waiting to be consumed, and a half-assembled one.
            rx._frame_queue.put((np.zeros((2, 2), np.uint16), {"block_id": 5}))
            rx._frame_buffers[5] = _FrameBuffer(5)

            # Unread datagrams sitting in the OS socket receive buffer.
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            for _ in range(3):
                sender.sendto(b"\x00" * 64, ("127.0.0.1", rx.port))
            sender.close()

            dropped = rx.flush()

            assert dropped == 1  # the one queued frame
            assert rx._frame_queue.qsize() == 0
            assert rx._frame_buffers == {}
            # Socket drained: a further read finds nothing (times out / would block).
            with pytest.raises((BlockingIOError, socket.timeout, OSError)):
                rx._sock.recv(65536)
        finally:
            rx.close()

    def test_flush_on_empty_receiver_is_noop(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            assert rx.flush() == 0
            assert rx._frame_queue.qsize() == 0
        finally:
            rx.close()


class TestPixelFormats:
    """Test pixel format definitions."""

    def test_mono16_properties(self):
        assert PIXEL_BPP[PIXEL_MONO16] == 2
        assert PIXEL_DTYPE[PIXEL_MONO16] == np.uint16

    def test_mono8_properties(self):
        assert PIXEL_BPP[PIXEL_MONO8] == 1
        assert PIXEL_DTYPE[PIXEL_MONO8] == np.uint8

    def test_all_formats_have_bpp_and_dtype(self):
        for fmt in PIXEL_BPP:
            assert fmt in PIXEL_DTYPE


class _FakeGvcp:
    def __init__(self, ip="127.0.0.1", scsp=None):
        self.camera_ip = ip
        self._scsp = scsp

    def read_reg(self, addr):
        if self._scsp is None:
            raise OSError("register not readable")
        assert addr == 0x0D1C
        return 0xABCD0000 | self._scsp


class TestFirewallPacket:
    @staticmethod
    def _fake_camera():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(2.0)
        return sock

    def test_packet_sent_from_receiver_port(self):
        cam = self._fake_camera()
        rx = GVSPReceiver(
            local_ip="127.0.0.1", camera_ip="127.0.0.1", camera_port=cam.getsockname()[1]
        )
        try:
            data, addr = cam.recvfrom(16)
            assert data == b"\x00"
            assert addr[1] == rx.port
        finally:
            rx.close()
            cam.close()

    def test_no_packet_without_camera_ip(self):
        cam = self._fake_camera()
        cam.settimeout(0.2)
        rx = GVSPReceiver(local_ip="127.0.0.1", camera_port=cam.getsockname()[1])
        try:
            rx.start()
            with pytest.raises(socket.timeout):
                cam.recvfrom(16)
        finally:
            rx.close()
            cam.close()

    def test_port_read_from_register_and_resent_on_start(self):
        cam = self._fake_camera()
        rx = GVSPReceiver(local_ip="127.0.0.1", gvcp_client=_FakeGvcp(scsp=cam.getsockname()[1]))
        try:
            cam.recvfrom(16)
            rx.start()
            data, _ = cam.recvfrom(16)
            assert data == b"\x00"
        finally:
            rx.close()
            cam.close()

    def test_port_zero_at_first_is_read_again_on_start(self):
        cam = self._fake_camera()
        gvcp = _FakeGvcp(scsp=0)
        rx = GVSPReceiver(local_ip="127.0.0.1", gvcp_client=gvcp)
        try:
            gvcp._scsp = cam.getsockname()[1]
            rx.start()
            data, _ = cam.recvfrom(16)
            assert data == b"\x00"
        finally:
            rx.close()
            cam.close()

    def test_unreadable_register_skips_packet(self):
        rx = GVSPReceiver(local_ip="127.0.0.1", gvcp_client=_FakeGvcp(scsp=None))
        try:
            assert rx._camera_port is None
        finally:
            rx.close()

    def test_explicit_port_overrides_register(self):
        rx = GVSPReceiver(local_ip="127.0.0.1", gvcp_client=_FakeGvcp(scsp=1111), camera_port=2222)
        try:
            assert rx._camera_port == 2222
        finally:
            rx.close()

    def test_closed_port_does_not_stop_receive_loop(self):
        dead = self._fake_camera()
        port = dead.getsockname()[1]
        dead.close()
        rx = GVSPReceiver(local_ip="127.0.0.1", camera_ip="127.0.0.1", camera_port=port)
        try:
            rx.start()
            time.sleep(0.3)
            assert rx._thread.is_alive()
        finally:
            rx.close()


class TestPacketSizeAndLocalIp:
    def test_packet_size_default_and_roundtrip(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            assert rx.packet_size == 1500
            rx.packet_size = 9000
            assert rx.packet_size == 9000
            assert rx._packet_data_size == 8992
        finally:
            rx.close()

    @pytest.mark.parametrize("bad", [8, 0, -1, 65536, 1500.0, "1500", None, True])
    def test_packet_size_rejects_invalid(self, bad):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            with pytest.raises(ValueError):
                rx.packet_size = bad
            assert rx.packet_size == 1500
        finally:
            rx.close()

    def test_packet_size_limits_accepted(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            rx.packet_size = 9
            assert rx.packet_size == 9
            rx.packet_size = 65535
            assert rx.packet_size == 65535
        finally:
            rx.close()

    def test_local_ip_is_bound_address_and_read_only(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            assert rx.local_ip == "127.0.0.1"
            with pytest.raises(AttributeError):
                rx.local_ip = "1.2.3.4"
        finally:
            rx.close()
        assert rx.local_ip == "127.0.0.1"  # still valid after close

    def test_local_ip_all_interfaces(self):
        rx = GVSPReceiver()
        try:
            assert rx.local_ip == "0.0.0.0"
        finally:
            rx.close()

    def test_trailer_uses_buffer_packet_size_after_mid_frame_change(self):
        rx = GVSPReceiver(local_ip="127.0.0.1")
        try:
            buf = _FrameBuffer(7)
            buf.leader_received = True
            buf.pixel_format = PIXEL_MONO16
            buf.width, buf.height = 4, 2  # 16 bytes
            buf.setup_buffer(8)  # buffer expects 2 packets of 8
            buf.expected_packets = 0  # force the trailer to compute it
            buf.write_packet(1, b"\x00" * 8)
            rx._frame_buffers[7] = buf
            rx.packet_size = 9000  # change mid-frame

            rx._handle_trailer(7, b"")

            assert rx._resend_stats["failed"] == 1  # 1 missing of 2, not 1 of 1
        finally:
            rx.close()
