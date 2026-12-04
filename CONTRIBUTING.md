# Contributing

Independent, original contributions are welcome under Apache-2.0. Discuss material API changes before submitting a pull request. Use English names, typed Python interfaces and clear docstrings. Include synthetic regression and negative cases, describe compatibility impact and document host persistence obligations.

~~~bash
python -m pip install -e '.[quality-test]'
python scripts/check_public_content.py
python -m unittest discover -s tests -v
~~~

Never submit real bank credentials, issuer certificates, taxpayer data or proprietary application source. For concurrency changes, add disposable PostgreSQL evidence where appropriate. See [Security](SECURITY.md) for private vulnerability reporting.
