"""Reject sparse and oversized extension headers before tarfile allocates them."""
import tarfile


def bounded_headers(fail, *, per_header=8*1024**2, total_headers=16*1024**2):
    class BoundedHeader(tarfile.TarInfo):
        def _budget(self, archive):
            total=getattr(archive,'_alred_extension_bytes',0)+self.size
            if self.size<0 or self.size>per_header or total>total_headers:
                fail('archive の拡張 header が上限を超えています。')
            archive._alred_extension_bytes=total

        def _proc_sparse(self, archive):
            fail('archive の外側 sparse member は許可しません。')

        def _proc_pax(self, archive):
            self._budget(archive)
            return super()._proc_pax(archive)

        def _proc_gnulong(self, archive):
            self._budget(archive)
            return super()._proc_gnulong(archive)
    return BoundedHeader
