"""real temporary POSIX filesystem only."""
import asyncio,os,tempfile,unittest
from pathlib import Path
from dataclasses import replace
from ing_anaf_sdk.local_fiscal_archive import LocalFiscalArchiveConfig,create_local_fiscal_archive

KEY="fiscal/issuer/original.xml"
VALUE=b"<Invoice>synthetic</Invoice>"
@unittest.skipUnless(os.name=="posix" and hasattr(os,"O_NOFOLLOW"),"POSIX safe-open required")
class LocalArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="sdk-fiscal-")
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.config=LocalFiscalArchiveConfig(str(self.root),"tenant","key-1",bytes([42])*32)
    async def archive(self,**patch): return await create_local_fiscal_archive(replace(self.config,**patch))
    async def test_encrypted_concurrent_reopen(self):
        a=await self.archive()
        await asyncio.gather(*(a.put(KEY,VALUE) for _ in range(8)))
        b=await self.archive()
        self.assertEqual(await b.get(KEY),VALUE)
        objects=list(self.root.iterdir())
        self.assertEqual(len(objects),1)
        self.assertNotEqual(objects[0].read_bytes(),VALUE)
    async def test_conflicting_writes(self):
        a=await self.archive()
        results=await asyncio.gather(a.put(KEY,VALUE),a.put(KEY,b"other"),return_exceptions=True)
        self.assertEqual(sum(x is None for x in results),1)
        self.assertEqual(await a.get(KEY),VALUE if results[0] is None else b"other")
    async def test_corruption_and_wrong_key(self):
        a=await self.archive();await a.put(KEY,VALUE)
        wrong=await self.archive(key=bytes([43])*32)
        with self.assertRaisesRegex(ValueError,"authentication"): await wrong.get(KEY)
        file=next(self.root.iterdir());data=bytearray(file.read_bytes());data[12]^=1;file.write_bytes(data)
        with self.assertRaisesRegex(ValueError,"authentication"): await a.get(KEY)
        with self.assertRaisesRegex(ValueError,"authentication"): await a.put(KEY,VALUE)
        self.assertEqual(file.read_bytes(),data)
    async def test_path_and_symlink(self):
        a=await self.archive();await a.put(KEY,VALUE)
        with self.assertRaisesRegex(ValueError,"key"): await a.put("../escape",VALUE)
        file=next(self.root.iterdir());file.unlink();file.symlink_to("/dev/null")
        with self.assertRaises((OSError,ValueError)): await a.get(KEY)
        with self.assertRaises((OSError,ValueError)): await a.put(KEY,VALUE)
        self.assertTrue(file.is_symlink())
    async def test_configuration(self):
        for patch in ({"directory":""},{"tenant_id":"bad tenant"},{"key_id":""},{"key":bytes(31)}):
            with self.assertRaises(ValueError): await self.archive(**patch)
        self.root.chmod(0o755)
        with self.assertRaisesRegex(ValueError,"private canonical"): await self.archive()
    async def test_exact_size_and_key_bounds(self):
        a=await self.archive()
        for k in ("","/absolute","x//y","x/./y","x/../y","x"*241,"x:y"):
            with self.assertRaisesRegex(ValueError,"key"): await a.put(k,VALUE)
        for v in (b"",bytes(10*1024*1024+1),"invalid"):
            with self.assertRaisesRegex(ValueError,"payload"): await a.put(KEY,v)
        self.assertEqual(list(self.root.iterdir()),[])
    async def test_truncation_preserves_original(self):
        a=await self.archive();await a.put(KEY,VALUE)
        file=next(self.root.iterdir());file.write_bytes(bytes(28))
        with self.assertRaisesRegex(ValueError,"object"): await a.get(KEY)
        with self.assertRaisesRegex(ValueError,"object"): await a.put(KEY,VALUE)
        self.assertEqual(file.read_bytes(),bytes(28))


    async def test_directory_replacement_and_permissions_fail_closed(self):
        a=await self.archive();await a.put(KEY,VALUE)
        self.root.chmod(0o755)
        with self.assertRaisesRegex(ValueError,"directory identity"):await a.get(KEY)
        self.root.chmod(0o700)
        with tempfile.TemporaryDirectory(prefix="sdk-archive-replacement-") as other:
            saved=Path(other)/"original"
            self.root.rename(saved)
            self.root.mkdir(mode=0o700)
            try:
                with self.assertRaisesRegex(ValueError,"directory identity"):await a.put("other.xml",VALUE)
                self.assertEqual(list(self.root.iterdir()),[])
            finally:
                self.root.rmdir()
                saved.rename(self.root)
        self.assertEqual(await a.get(KEY),VALUE)
