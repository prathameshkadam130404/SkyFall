"""SkyFall's own task test set: about thirty everyday Windows tasks with automatic checks.

The runner (`python -m skyfall_brain.evals`) types each task into a running SkyFall through its
eval inbox, then measures whether the task succeeded, how long the first action took, how long
the whole task took and how often a person had to step in. It drives the real desktop, so it
only ever runs when a person starts it; the automated test suite never does.
"""
