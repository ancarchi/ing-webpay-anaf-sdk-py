"""Tests for upload response."""
import unittest
from ing_anaf_sdk.upload_response import parse_anaf_upload_acknowledgement as parse
class UploadResponseTests(unittest.TestCase):
    def test_accepted(self):
        for xml in [
            '<header ExecutionStatus="0" index_incarcare="12345"/>',
            '<?xml version="1.0"?><header xmlns="x" ExecutionStatus="0" index_incarcare="12345"/>',
            "<header ExecutionStatus='0' index_incarcare='12345'></header>",
            '<a:header xmlns:a="urn:synthetic" ExecutionStatus="0" index_incarcare="12345"/>',
        ]:
            with self.subTest(xml=xml): self.assertEqual(parse(xml),{"kind":"accepted","uploadIndex":"12345"})
    def test_fail_closed(self):
        for xml in [
            '<header ExecutionStatus="1" index_incarcare="12345"/>',
            '<header ExecutionStatus="0"/>','<header index_incarcare="12345"/>',
            '<header ExecutionStatus="0" index_incarcare="12345" index_incarcare="999"/>',
            '<header ExecutionStatus="0" ExecutionStatus="1" index_incarcare="12345"/>',
            '<html><header ExecutionStatus="0" index_incarcare="12345"/></html>',
            '<header ExecutionStatus="0" index_incarcare="../../etc/passwd"/>',
            '<!DOCTYPE header><header ExecutionStatus="0" index_incarcare="12345"/>','',
            '<header ExecutionStatus="0" index_incarcare="12345"/>trailing',
            '<header ExecutionStatus="0" index_incarcare="12345">',
            '<header ExecutionStatus="0" index_incarcare="12345"><Errors/></header>',
            '<header ExecutionStatus="0" index_incarcare="12345" errorMessage="rejected"/>',
            '<header ExecutionStatus="0" index_incarcare="12345" broken/>',
            '<header ExecutionStatus="0" index_incarcare="12345" other="a" other="b"/>',
            "<header note=' ExecutionStatus=\"0\" index_incarcare=\"12345\" '/>",
            '<bad:header ExecutionStatus="0" index_incarcare="12345"/>',
            '<a:header xmlns:a="urn:synthetic" a:extra="x" ExecutionStatus="0" index_incarcare="12345"/>',
            '<header a:extra="x" ExecutionStatus="0" index_incarcare="12345"/>',
        ]:
            with self.subTest(xml=xml): self.assertEqual(parse(xml)["kind"],"unverified")
