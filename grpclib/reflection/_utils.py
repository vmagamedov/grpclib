from typing import List, Set, Tuple

from google.protobuf.descriptor import FileDescriptor
from google.protobuf.descriptor_pb2 import FileDescriptorProto


def _collect_file_descriptors(
    file_descriptor: FileDescriptor,
) -> List[bytes]:
    descriptors: List[bytes] = []
    seen: Set[str] = set()
    stack: List[Tuple[FileDescriptor, bool]] = [(file_descriptor, False)]
    while stack:
        fd, visited = stack.pop()
        if visited:
            proto = FileDescriptorProto()
            fd.CopyToProto(proto)  # type: ignore
            descriptors.append(proto.SerializeToString())
        elif fd.name not in seen:
            seen.add(fd.name)
            stack.append((fd, True))
            for dep in reversed(fd.dependencies):
                if dep.name not in seen:
                    stack.append((dep, False))
    return descriptors
