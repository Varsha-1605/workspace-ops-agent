import logging

# Silent unless app.py or cli.py calls setup_logging(), so tests and imports stay quiet.
logging.getLogger(__name__).addHandler(logging.NullHandler())
