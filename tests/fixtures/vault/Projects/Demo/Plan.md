---
type: plan
project: Demo
---
# Demo plan
Ship the demo.

## Design
status:: done
accept:: design agreed

## Build
needs:: design

### API
code:: src/api.py
size:: M
accept:: endpoints return 200

### UI
code:: src/ui/
needs:: api
size:: L

### Shared model
code:: src/api.py
size:: S
accept:: model tests pass

## Ship decision
kind:: decision
needs:: build

## Launch
needs:: [[#Ship decision]]
accept:: live
