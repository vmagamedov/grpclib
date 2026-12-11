import importlib
from typing import Optional, get_type_hints

import pytest

from grpclib import client, server
from grpclib.testing import ChannelFor


def test_const_imports():
    const = importlib.import_module('grpclib.const')
    assert getattr(const, 'Cardinality')
    assert getattr(const, 'Handler')


def test_client_imports():
    client = importlib.import_module('grpclib.client')
    assert getattr(client, 'Channel')
    assert getattr(client, 'UnaryUnaryMethod')
    assert getattr(client, 'UnaryStreamMethod')
    assert getattr(client, 'StreamUnaryMethod')
    assert getattr(client, 'StreamStreamMethod')


@pytest.mark.parametrize('context_manager', [
    client.Channel, client.Stream, server.Server, server.Stream, ChannelFor,
])
def test_async_context_manager_exit_return_type(context_manager):
    assert get_type_hints(context_manager.__aexit__)['return'] == Optional[bool]
