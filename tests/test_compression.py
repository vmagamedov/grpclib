import gzip
import struct
import zlib

from asyncio import Queue
from collections import namedtuple
from unittest.mock import Mock

import pytest

from multidict import MultiDict

from grpclib.const import Status, Cardinality, Compression
from grpclib.events import _DispatchServerEvents
from grpclib.stream import send_message, recv_message, _compress, _decompress
from grpclib.server import Stream
from grpclib.metadata import encode_metadata
from grpclib.exceptions import GRPCError
from grpclib.encoding.proto import ProtoCodec

from dummy_pb2 import DummyRequest, DummyReply


SendHeaders = namedtuple('SendHeaders', 'headers, end_stream')
SendData = namedtuple('SendData', 'data, end_stream')


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class H2TransportStub:
    def is_closing(self):
        return False


class H2StreamStub:
    """Minimal protocol.Stream stub with compression support."""
    _transport = H2TransportStub()
    compression = None

    def __init__(self):
        self.connection = Mock()
        self.connection.messages_sent = 0
        self.__headers__ = Queue()
        self.__data__ = Queue()
        self.__events__ = []
        self._recv_queue = Queue()
        self._buffer = b''

    async def send_data(self, data, end_stream=False):
        self.__events__.append(SendData(data, end_stream))

    async def send_headers(self, headers, end_stream=False):
        self.__events__.append(SendHeaders(headers, end_stream))

    async def recv_data(self, size):
        if size == 0:
            return b''
        while len(self._buffer) < size:
            chunk = await self._recv_queue.get()
            if not chunk:
                return b''
            self._buffer += chunk
        result = self._buffer[:size]
        self._buffer = self._buffer[size:]
        return result

    def feed_data(self, data):
        """Feed raw bytes into the recv queue for recv_data to consume."""
        self._recv_queue.put_nowait(data)

    @property
    def closable(self):
        return True

    def reset_nowait(self, error_code=None):
        pass


def encode_message(message):
    message_bin = message.SerializeToString()
    return (struct.pack('?', False)
            + struct.pack('>I', len(message_bin))
            + message_bin)


def encode_compressed_message(message, algorithm):
    message_bin = message.SerializeToString()
    compressed = _compress(message_bin, algorithm)
    return (struct.pack('?', True)
            + struct.pack('>I', len(compressed))
            + compressed)


# ---------------------------------------------------------------------------
# _compress / _decompress unit tests
# ---------------------------------------------------------------------------

class TestCompressDecompress:

    def test_gzip_roundtrip(self):
        data = b'hello world' * 100
        compressed = _compress(data, Compression.Gzip)
        assert compressed != data
        assert _decompress(compressed, Compression.Gzip) == data

    def test_deflate_roundtrip(self):
        data = b'hello world' * 100
        compressed = _compress(data, Compression.Deflate)
        assert compressed != data
        assert _decompress(compressed, Compression.Deflate) == data

    def test_gzip_uses_gzip_format(self):
        data = b'test data' * 50
        compressed = _compress(data, Compression.Gzip)
        assert gzip.decompress(compressed) == data

    def test_deflate_uses_zlib_format(self):
        data = b'test data' * 50
        compressed = _compress(data, Compression.Deflate)
        assert zlib.decompress(compressed) == data

    def test_unsupported_algorithm_compress(self):
        with pytest.raises(ValueError, match='Unsupported compression'):
            _compress(b'data', Compression.NoCompression)

    def test_unsupported_algorithm_decompress(self):
        with pytest.raises(ValueError, match='Unsupported compression'):
            _decompress(b'data', Compression.NoCompression)


# ---------------------------------------------------------------------------
# send_message compression tests
# ---------------------------------------------------------------------------

class TestSendMessageCompression:

    @pytest.mark.asyncio
    async def test_no_compression_by_default(self):
        stub = H2StreamStub()
        codec = ProtoCodec()
        # Use a large message so compression would be beneficial
        msg = DummyReply(value='x' * 1000)
        await send_message(stub, codec, msg, DummyReply)

        assert len(stub.__events__) == 1
        data = stub.__events__[0].data
        flag = struct.unpack('?', data[:1])[0]
        assert flag is False

    @pytest.mark.asyncio
    async def test_compressed_when_beneficial(self):
        stub = H2StreamStub()
        stub.compression = Compression.Gzip
        codec = ProtoCodec()
        # Large repetitive message — compression will be beneficial
        msg = DummyReply(value='x' * 1000)
        await send_message(stub, codec, msg, DummyReply)

        assert len(stub.__events__) == 1
        data = stub.__events__[0].data
        flag = struct.unpack('?', data[:1])[0]
        assert flag is True
        length = struct.unpack('>I', data[1:5])[0]
        compressed_payload = data[5:]
        assert len(compressed_payload) == length
        # Verify the compressed data can be decompressed
        original_bin = codec.encode(msg, DummyReply)
        assert gzip.decompress(compressed_payload) == original_bin

    @pytest.mark.asyncio
    async def test_skip_compression_when_not_beneficial(self):
        stub = H2StreamStub()
        stub.compression = Compression.Gzip
        codec = ProtoCodec()
        # Tiny message — compression won't reduce size
        msg = DummyReply(value='x')
        await send_message(stub, codec, msg, DummyReply)

        assert len(stub.__events__) == 1
        data = stub.__events__[0].data
        flag = struct.unpack('?', data[:1])[0]
        assert flag is False

    @pytest.mark.asyncio
    async def test_deflate_compression(self):
        stub = H2StreamStub()
        stub.compression = Compression.Deflate
        codec = ProtoCodec()
        msg = DummyReply(value='y' * 1000)
        await send_message(stub, codec, msg, DummyReply)

        data = stub.__events__[0].data
        flag = struct.unpack('?', data[:1])[0]
        assert flag is True
        compressed_payload = data[5:]
        original_bin = codec.encode(msg, DummyReply)
        assert zlib.decompress(compressed_payload) == original_bin

    @pytest.mark.asyncio
    async def test_no_compression_identity(self):
        stub = H2StreamStub()
        stub.compression = Compression.NoCompression
        codec = ProtoCodec()
        msg = DummyReply(value='x' * 1000)
        await send_message(stub, codec, msg, DummyReply)

        data = stub.__events__[0].data
        flag = struct.unpack('?', data[:1])[0]
        assert flag is False

    @pytest.mark.asyncio
    async def test_end_stream_flag_passed_through(self):
        stub = H2StreamStub()
        stub.compression = Compression.Gzip
        codec = ProtoCodec()
        msg = DummyReply(value='z' * 1000)
        await send_message(stub, codec, msg, DummyReply, end=True)

        assert stub.__events__[0].end_stream is True


# ---------------------------------------------------------------------------
# recv_message compression tests
# ---------------------------------------------------------------------------

class TestRecvMessageCompression:

    @pytest.mark.asyncio
    async def test_recv_uncompressed(self):
        stub = H2StreamStub()
        codec = ProtoCodec()
        msg = DummyReply(value='pong')
        stub.feed_data(encode_message(msg))

        result = await recv_message(stub, codec, DummyReply)
        assert result.value == 'pong'

    @pytest.mark.asyncio
    async def test_recv_compressed_gzip(self):
        stub = H2StreamStub()
        stub.compression = Compression.Gzip
        codec = ProtoCodec()
        msg = DummyReply(value='pong')
        stub.feed_data(encode_compressed_message(msg, Compression.Gzip))

        result = await recv_message(stub, codec, DummyReply)
        assert result.value == 'pong'

    @pytest.mark.asyncio
    async def test_recv_compressed_deflate(self):
        stub = H2StreamStub()
        stub.compression = Compression.Deflate
        codec = ProtoCodec()
        msg = DummyReply(value='pong')
        stub.feed_data(encode_compressed_message(msg, Compression.Deflate))

        result = await recv_message(stub, codec, DummyReply)
        assert result.value == 'pong'

    @pytest.mark.asyncio
    async def test_recv_compressed_no_algorithm_raises(self):
        """Compressed flag set but no grpc-encoding — must raise INTERNAL."""
        stub = H2StreamStub()
        # compression is None — no algorithm negotiated
        codec = ProtoCodec()
        msg = DummyReply(value='pong')
        stub.feed_data(encode_compressed_message(msg, Compression.Gzip))

        with pytest.raises(GRPCError) as exc_info:
            await recv_message(stub, codec, DummyReply)
        assert exc_info.value.status == Status.INTERNAL
        assert 'grpc-encoding' in str(exc_info.value.message)

    @pytest.mark.asyncio
    async def test_recv_eof(self):
        stub = H2StreamStub()
        stub.compression = Compression.Gzip
        codec = ProtoCodec()
        stub.feed_data(b'')

        result = await recv_message(stub, codec, DummyReply)
        assert result is None


# ---------------------------------------------------------------------------
# encode_metadata compression header tests
# ---------------------------------------------------------------------------

class TestEncodeMetadataCompression:

    def test_grpc_encoding_allowed(self):
        result = encode_metadata({'grpc-encoding': 'gzip'})
        assert result == [('grpc-encoding', 'gzip')]

    def test_grpc_accept_encoding_allowed(self):
        result = encode_metadata({'grpc-accept-encoding': 'gzip, deflate'})
        assert result == [('grpc-accept-encoding', 'gzip, deflate')]

    def test_other_grpc_keys_still_rejected(self):
        with pytest.raises(ValueError, match='Invalid metadata key'):
            encode_metadata({'grpc-internal': 'value'})

    def test_grpc_timeout_still_rejected(self):
        with pytest.raises(ValueError, match='Invalid metadata key'):
            encode_metadata({'grpc-timeout': '100m'})


# ---------------------------------------------------------------------------
# Server Stream compression tests
# ---------------------------------------------------------------------------

class TestServerStreamCompression:

    @pytest.fixture
    def stub(self):
        return H2StreamStub()

    @pytest.fixture
    def stream(self, stub):
        s = Stream(stub, '/svc/Method', Cardinality.UNARY_UNARY,
                   DummyRequest, DummyReply,
                   codec=ProtoCodec(), status_details_codec=None,
                   dispatch=_DispatchServerEvents())
        s.metadata = MultiDict()
        return s

    @pytest.mark.asyncio
    async def test_send_initial_metadata_includes_grpc_encoding(
        self, stub, stream,
    ):
        stub.compression = Compression.Gzip
        async with stream:
            await stream.send_initial_metadata()
            await stream.send_message(DummyReply(value='pong'))
        headers = stub.__events__[0].headers
        header_dict = dict(headers)
        assert header_dict.get('grpc-encoding') == 'gzip'

    @pytest.mark.asyncio
    async def test_send_initial_metadata_no_encoding_without_compression(
        self, stub, stream,
    ):
        async with stream:
            await stream.send_initial_metadata()
            await stream.send_trailing_metadata(status=Status.UNKNOWN)
        headers = stub.__events__[0].headers
        header_dict = dict(headers)
        assert 'grpc-encoding' not in header_dict

    @pytest.mark.asyncio
    async def test_send_initial_metadata_deflate(self, stub, stream):
        stub.compression = Compression.Deflate
        async with stream:
            await stream.send_initial_metadata()
            await stream.send_message(DummyReply(value='pong'))
        headers = stub.__events__[0].headers
        header_dict = dict(headers)
        assert header_dict.get('grpc-encoding') == 'deflate'


# ---------------------------------------------------------------------------
# Compression enum tests
# ---------------------------------------------------------------------------

class TestCompressionEnum:

    def test_values(self):
        assert Compression.NoCompression.value == 'identity'
        assert Compression.Gzip.value == 'gzip'
        assert Compression.Deflate.value == 'deflate'

    def test_from_value(self):
        assert Compression('gzip') is Compression.Gzip
        assert Compression('deflate') is Compression.Deflate
        assert Compression('identity') is Compression.NoCompression

    def test_invalid_value(self):
        with pytest.raises(ValueError):
            Compression('snappy')
