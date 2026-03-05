import abc
import gzip
import struct
import zlib

from typing import Type, TypeVar, Optional, AsyncIterator, TYPE_CHECKING, cast

from .const import Compression, Status
from .exceptions import GRPCError

if TYPE_CHECKING:
    from .protocol import Stream
    from .encoding.base import CodecBase


_SendType = TypeVar('_SendType')
_RecvType = TypeVar('_RecvType')


def _compress(data: bytes, algorithm: Compression) -> bytes:
    if algorithm is Compression.Gzip:
        return gzip.compress(data)
    if algorithm is Compression.Deflate:
        return zlib.compress(data)
    raise ValueError(f'Unsupported compression algorithm: {algorithm}')


def _decompress(data: bytes, algorithm: Compression) -> bytes:
    if algorithm is Compression.Gzip:
        return gzip.decompress(data)
    if algorithm is Compression.Deflate:
        return zlib.decompress(data)
    raise ValueError(f'Unsupported compression algorithm: {algorithm}')


async def recv_message(
    stream: 'Stream',
    codec: 'CodecBase',
    message_type: Type[_RecvType],
) -> Optional[_RecvType]:
    meta = await stream.recv_data(5)
    if not meta:
        return None

    compressed_flag = struct.unpack('?', meta[:1])[0]
    message_len = struct.unpack('>I', meta[1:])[0]
    message_bin = await stream.recv_data(message_len)
    assert len(message_bin) == message_len, \
        '{} != {}'.format(len(message_bin), message_len)

    if compressed_flag:
        algorithm = stream.compression
        if algorithm is None:
            raise GRPCError(Status.INTERNAL,
                            'Compressed flag set but no grpc-encoding '
                            'specified')
        message_bin = _decompress(message_bin, algorithm)

    message = codec.decode(message_bin, message_type)
    return cast(_RecvType, message)


async def send_message(
    stream: 'Stream',
    codec: 'CodecBase',
    message: _SendType,
    message_type: Type[_SendType],
    *,
    end: bool = False,
) -> None:
    reply_bin = codec.encode(message, message_type)

    algorithm = stream.compression
    if algorithm is not None and algorithm is not Compression.NoCompression:
        compressed = _compress(reply_bin, algorithm)
        if len(compressed) < len(reply_bin):
            reply_data = (struct.pack('?', True)
                          + struct.pack('>I', len(compressed))
                          + compressed)
            await stream.send_data(reply_data, end_stream=end)
            return

    reply_data = (struct.pack('?', False)
                  + struct.pack('>I', len(reply_bin))
                  + reply_bin)
    await stream.send_data(reply_data, end_stream=end)


class StreamIterator(AsyncIterator[_RecvType], metaclass=abc.ABCMeta):

    @abc.abstractmethod
    async def recv_message(self) -> Optional[_RecvType]:
        pass

    def __aiter__(self) -> AsyncIterator[_RecvType]:
        return self

    async def __anext__(self) -> _RecvType:
        message = await self.recv_message()
        if message is None:
            raise StopAsyncIteration()
        else:
            return message
