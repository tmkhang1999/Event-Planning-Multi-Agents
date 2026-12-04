import os

from modules.services.common import load_and_merge_examples

# Relative to this file, so the app and the tests can start from any working directory.
folder_path = os.path.dirname(os.path.abspath(__file__))
sql_examples = load_and_merge_examples(folder_path)
