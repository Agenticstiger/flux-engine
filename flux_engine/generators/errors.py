# Copyright 2026 Agentics Transformation Limited
#
# SPDX-License-Identifier: Apache-2.0

"""Error codes raised when a generator plugin is looked up, allowed, loaded and run.

KERNEL-SPEC §13 gives 3000 to "seam/conformance", and the seam's own codes
fill ``FLX-3101`` to ``FLX-3113``, so a generator plugin's refusals take the
next numbers of that family.

This module imports nothing beyond the error catalog, so ``fluxsim explain``
and the documentation generator can load every code without any plugin
installed.
"""

from __future__ import annotations

from flux_engine.core.errors import ErrorCode, register

__all__ = [
    "FLX_3114",
    "FLX_3115",
    "FLX_3116",
    "FLX_3117",
    "FLX_3118",
    "FLX_3119",
    "FLX_3120",
    "FLX_3121",
    "FLX_3122",
    "FLX_3123",
    "FLX_3124",
    "FLX_3126",
    "FLX_3127",
    "FLX_3128",
    "FLX_3129",
]

FLX_3114: ErrorCode = register(
    "FLX-3114",
    "no generator plugin entry point has that name",
    "A bundle names a generator plugin by an entry-point name: a letter, then letters, "
    "digits, underscores, dots or hyphens, and never a module path, a file or an object "
    "reference. The engine reads only the entry points the group flux_engine.generators "
    "lists in the plugin directory that --generator-path names, and it found none of that "
    "name. The message says what the directory has. Install the distribution that "
    "provides the plugin into that directory, or correct the name in the bundle. Nothing "
    "was imported.",
)

FLX_3115: ErrorCode = register(
    "FLX-3115",
    "two generator plugin entry points have one name",
    "A plugin is named by its entry point, so exactly one entry point of that name must "
    "exist. When two installed distributions register the same name, the engine does "
    "not take the first on sys.path, because which one comes first depends on the "
    "environment and on the current directory. The message names every distribution and "
    "version that registers the name. Uninstall all but the distribution the bundle "
    "pins. Nothing was imported.",
)

FLX_3116: ErrorCode = register(
    "FLX-3116",
    "a generator plugin comes from another distribution or version than the bundle pins",
    "A bundle pins the distribution and the exact version that must provide a plugin. "
    "The distribution is compared by its normalized name (lower case, with every run of "
    "hyphens, underscores and dots as one hyphen), and the version as written. The "
    "message names the distribution and version the entry point comes from and the ones "
    "the bundle declares. Install the pinned version, or change the pin in the bundle "
    "and review the change. Nothing was imported.",
)

FLX_3117: ErrorCode = register(
    "FLX-3117",
    "a generator plugin is not installed where its code is",
    "A plugin loads only from the plugin directory that --generator-path names, filled "
    "with pip install --only-binary :all: --target DIR. The directory must be on no "
    "sys.path (the current directory counts) and must not be, hold or lie under a site "
    "directory. Every distribution in it must have a RECORD that can be read and lists no "
    ".pth file, no sitecustomize or usercustomize module and no path that is absolute, "
    "holds a .. component or leaves the directory, and must not be an editable install. "
    "The plugin must not provide a top-level name the engine's own environment can "
    "import, since that copy would run instead of the checked file, and neither it nor a "
    "distribution it requires may provide a standard-library name or one that stands in "
    "for a dependency of the engine the environment lacks; install such a plugin with "
    "--no-deps and its own dependencies only. The plugin's top-level module must lie in "
    "the directory, be listed in its RECORD, and lie under none of the bundle directory, "
    "the state directory and the current directory unless that directory strictly holds "
    "the plugin directory. A plugin found in the engine's own environment is refused "
    "too: its .pth files would run in every interpreter of it. The message names the "
    "distribution and the reason. Nothing was imported.",
)

FLX_3118: ErrorCode = register(
    "FLX-3118",
    "the code a generator plugin loaded is not the code that was checked",
    "The engine checks where a plugin's top-level module is before it imports anything. "
    "After the import it checks again that the loaded object's module file lies inside "
    "that checked package and, for an installed distribution, is listed in its RECORD. "
    "A module swapped between the check and the import (a changed sys.path, or a "
    "module already in sys.modules) fails this check, and so does an entry point whose "
    "loaded object has no module file. The message names the file found and the package "
    "expected. Reinstall the plugin and run the command again. A plugin whose import or "
    "factory raises is FLX-3124.",
)

FLX_3119: ErrorCode = register(
    "FLX-3119",
    "a declared generator plugin was not allowed on the command line",
    "A bundle is untrusted input, and any installed distribution can register an entry "
    "point, so a bundle's declaration alone never loads a plugin. A command that would "
    "import one (plan, run, apply when it generates rows, and replay) needs "
    "--allow-generator NAME for each plugin the bundle names, and there is no "
    "environment variable and no bundle key for it. The message names the plugins the "
    "bundle declares and the ones the command allowed. A plugin is trusted code that runs "
    "with the rights of the person who runs it, so only the person running fluxsim decides "
    "whether a plugin runs, after reviewing it, and they do so by adding "
    "--allow-generator NAME themselves. An agent never adds --allow-generator on its own "
    "judgement: it stops and asks that person, naming the plugin. A plugin runs in a "
    "worker process under a sandbox where one can be applied, and with --generator-sandbox "
    "none in an unconfined worker, so allow only plugins you trust, and run a bundle you "
    "did not write in a container with no network. Nothing was imported.",
)

FLX_3120: ErrorCode = register(
    "FLX-3120",
    "a generator plugin states something other than the bundle declares",
    "The bundle declares each plugin's grade, its privacy account (the unit of "
    "privacy, the loss and the accounting, for P4), its model digest and its "
    "reproducibility, and the declaration is bound into inputDigest. The plugin's own "
    "statement is read after it loads and before any row is drawn, and it must repeat "
    "the declaration exactly, so a plugin cannot claim more than the bundle was "
    "reviewed for. The message names each part that differs. Correct the bundle or the "
    "plugin, and review the change.",
)

FLX_3121: ErrorCode = register(
    "FLX-3121",
    "a generator plugin returned values its expose does not accept",
    "The engine asks a plugin for the columns it generates, for rows start to stop, and "
    "checks what comes back before any of it is written: one list per requested column, "
    "each as long as the range, and every value against its column: its type, its "
    "nullability, its declared range, its length and its levels, and the contract's "
    "checks, which the engine holds on every row it covers. It refuses the first failure, "
    "naming the plugin, the column and the row, and repairs nothing. A worker's answer is refused the same way when one value is larger than "
    "the 64 MiB frame of the worker, or is one the frames cannot carry: a whole number with more "
    "digits than the interpreter writes, or text that is not Unicode. The message never "
    "quotes a value. A plugin that raises is refused the same way, by the name of the "
    "error. Correct the plugin, or the declaration the plugin is held to.",
)

FLX_3122: ErrorCode = register(
    "FLX-3122",
    "a plan that declares a generator plugin must stage its rows",
    "A plugin's values are not drawn from the engine's kernel, and many models give the "
    "same bytes only in the environment that ran them, so the run of a bundle that "
    "declares generators is generated once, at plan, and its stored bytes are what "
    "apply commits. A plan made with --no-stage keeps only plan.json and leaves apply to "
    "generate again, which a plugin's run never does, so it is refused before any plugin "
    "code runs. Plan without --no-stage, or use fluxsim run, which holds its execution "
    "in memory and writes it once.",
)

FLX_3123: ErrorCode = register(
    "FLX-3123",
    "a generator plugin's run is committed from its stage, never generated again",
    "apply --run-id commits the rows that plan staged for a bundle that declares "
    "generators, after checking them against their record, and it never asks a plugin "
    "for them a second time. A run that is already committed is kept as it stands: apply, "
    "run and the Python facade neither ask the plugin again nor write its directory, and "
    "apply --run-id RUN_ID --sink delivers its files without the plugin. It refuses when "
    "the run has no stage made for this plan (none was made, or it was made for another "
    "--simulation-id or --zone than this call names): run fluxsim plan again without "
    "--no-stage, and apply with the --simulation-id and --zone it was planned with. It "
    "refuses --strict-coverage, on apply and on run alike, because it asks for the rows to "
    "be generated again and a kept run records no coverage to check: apply or run "
    "without it, or plan with it. It also refuses --shard, because a share would ask the "
    "plugin for its rows, and the stage holds the whole run: apply the run whole. Whether "
    "a run's plugin bytes are stored is decided by the bundle's declaration, never by "
    "plan.json, which sits in a state directory that can be "
    "written by someone else: a plan.json whose generators record is missing or differs from "
    "the declaration (the plugin, its distribution and version, the grade, the privacy "
    "account, the model digest or the model's descriptor) is refused by apply, replay and ship, and the message "
    "quotes no value; plan the run again. replay verifies by generating again, so it is "
    "refused, and says that it verified nothing and that the stored bytes are the run of "
    "record, for a plugin the bundle declares none, for an editable install, and for one "
    "declared environment when the environment it measures is not the recorded one; a "
    "replay never exits 0 from the stored run.",
)

FLX_3124: ErrorCode = register(
    "FLX-3124",
    "a generator plugin could not be loaded",
    "The engine imports the plugin's module and calls its factory only after the "
    "bundle, the command line and the installation checks have passed. Any exception "
    "raised by either step, such as a syntax error or an error at import, an entry "
    "point that names nothing, a module that is missing or a factory that raises, "
    "ends the command with this code. The message names the expose, the plugin the "
    "bundle declares, the phase (importing the module, or calling the factory), and "
    "the type and first line of the exception. A missing module is named, and the "
    "message says whether it is the plugin's own module or one it imports. The "
    "message never quotes the plugin's options and prints no traceback. Install the "
    "plugin's dependencies, or correct the plugin, and run the command again.",
)

FLX_3126: ErrorCode = register(
    "FLX-3126",
    "no sandbox can be applied to a generator plugin on this machine",
    "A generator plugin runs in a worker process of its own, under the platform's deny-default "
    "sandbox: Seatbelt on macOS, and on Linux bubblewrap when a probe run of it works, else "
    "Landlock and seccomp, which the worker applies to itself before any plugin code runs. None "
    "of them could be applied here, or the worker could not confine itself, so the command was "
    "refused before any plugin code ran. The message says what was missing: sandbox-exec, which "
    "Apple marks deprecated, a bubblewrap of 0.12.0 or later that runs, a kernel with Landlock, "
    "an architecture the seccomp filter knows, or a platform with a sandbox at all (Windows has "
    "none the engine applies). Install bubblewrap, or run on a kernel with Landlock. Only the "
    "person running fluxsim may run the plugin unconfined, in an unconfined worker process of "
    "its own (never in the engine's process) with their rights, by adding --generator-sandbox "
    "none to their own command after reviewing the plugin; the plan and EVIDENCE.md then "
    "record the run as unsandboxed.",
)

FLX_3127: ErrorCode = register(
    "FLX-3127",
    "a generator plugin's sandboxed worker failed",
    "The worker a generator plugin runs in ended before it answered, closed its pipe, sent "
    "something that is not its protocol (a frame past its bound, a value that does not read, a "
    "shape other than the one asked for), was never sent a request of the engine's that is "
    "larger than the frame bound or nests too deep, or passed one of its limits: an hour of wall clock "
    "or of CPU, or half of the machine's physical memory. The engine ended the worker, and the "
    "command stopped: nothing it would have made is written. The message names the plugin and "
    "what happened, and quotes no value of the data; when the worker wrote to its standard "
    "error, the message quotes the end of it, scrubbed and cut short. A plugin that needs more time or memory than the limits "
    "allow, or one that writes to its standard streams in a way the sandbox refuses, is the "
    "plugin's to change.",
)

FLX_3128: ErrorCode = register(
    "FLX-3128",
    "a generator plugin's model needs a store the command names",
    "The bundle declares a generator plugin's model by its digest, its size and its media type, "
    "so the engine reads the model's bytes from an artefact store and hands them to the plugin "
    "in its worker. The store is named only on the command line, with --generator-store DIR, "
    "never by a bundle, a profile or an environment variable, and this command named none, or "
    "named one that is, or lies inside, the state directory where the engine writes its runs, so it "
    "was refused before any plugin code ran. The message names the exposes that declare a model, and the store when it is the store that was refused. Add "
    "--generator-store (or the store of the AllowedGenerators a Python caller passes as allow_generators) with the directory that holds the model, laid out as an OCI image layout "
    "(an oci-layout file, index.json and blobs/sha256/), and run the command again. A declaration "
    "that names its model by its digest alone is handed no bytes and needs no store.",
)

FLX_3129: ErrorCode = register(
    "FLX-3129",
    "a generator plugin did not take the model the engine handed it",
    "The engine read the plugin's model from the store by its size and then its digest, checked "
    "the plugin's statement, and sent the bytes to the plugin's worker, where the plugin's "
    "load_model(data) takes them. The plugin has no load_model method, or the method raised. The "
    "message names the plugin and the expose, and the class of the exception when one was "
    "raised; it never quotes the exception's text or a byte of the model. Give the plugin a "
    "load_model method that reads the model from bytes in memory (the plugin never opens a file "
    "in its sandbox), or correct the model, and run the command again.",
)
