# Appliance behavior

An appliance can expose several simultaneous aspects of its operation. Its controls,
reported status and the app's display can change at different times.

## Language

**Operating state**:
The overall condition inferred from an appliance report, such as running, paused or faulted.

**Cycle phase**:
A step within a programme, such as rinsing. A phase can persist across a pause.

**Requested action**:
A change requested by the user or a scheduler. The appliance can reject or delay it.

**Predicted state**:
A state displayed in anticipation of a response to an action.

**Reported transition**:
A change between two operating states observed in successive appliance reports.

**State rule**:
A condition that determines the operating state from a report. Several conditions can match,
so their order matters.
