# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project hygiene: packaging, CI, tests, docs site
- Orchestrator: one chat, fixed at the top of the yard, that sees every other chat's
  brief and recommended prompts and can prompt, answer, open and end them
- Sign: a card whose run or dry run failed offers "Fix in a new chat"
- Sign: `dispatch-sign add` rehearses the script first and queues nothing if that fails
- Sign: a run that pauses for a chat to do something shows as "Waiting on Claude", not as failed

### Fixed

- Sign: a stopped run shows the script's own reason, also when its STOP line has a date in it
- A chat whose turn was interrupted no longer shows as working until its next turn
