## MODIFIED Requirements

### Requirement: Inferred install step
When no policy file exists, the system SHALL infer an install command from the same fixed table: a base commit with `pyproject.toml` and a regular-file `uv.lock` gives `uv sync --frozen`. It SHALL infer no install command otherwise, and SHALL label the inferred install INFERRED like inferred checks. An inferred install SHALL also carry the registries its tool needs (`pypi.org` and `files.pythonhosted.org` for `uv sync --frozen`), so the install window opens; with no inferred install there are no registries. Language knowledge for installs and their registries MUST live in the inference table only.

#### Scenario: uv project
- **WHEN** the base has `pyproject.toml` and `uv.lock`
- **THEN** the inferred policy has install command `uv sync --frozen`, source INFERRED, and network registries `pypi.org` and `files.pythonhosted.org`

#### Scenario: pyproject without lockfile
- **WHEN** the base has `pyproject.toml` and no `uv.lock`
- **THEN** no install command and no registries are inferred and the check still is

#### Scenario: Lockfile read from base
- **WHEN** a `uv.lock` exists only in the working tree
- **THEN** it is ignored and no install command is inferred

#### Scenario: Not inferable
- **WHEN** the lockfile pins dependencies the VM cannot fetch (private git sources)
- **THEN** inference still produces the same install command, the baseline install fails, and the run ends `ESCALATE(infra)` naming the blocked host; such a repo needs a declared `install`

#### Scenario: Install is part of the cache key
- **WHEN** two inferred policies differ only in their install command
- **THEN** their baseline cache keys differ

#### Scenario: The install window opens for an inferred install
- **WHEN** a run uses an inferred policy with the uv install
- **THEN** the install runs with `pypi.org` and `files.pythonhosted.org` allowed, the network is closed again afterwards, and the baseline install no longer fails with a blocked-host error for those two hosts
