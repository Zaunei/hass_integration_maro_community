# MARO Community

How this integration recognises and follows a MARO espresso machine from Home Assistant, and what it concludes when the machine stops answering.

## Language

**Event stream**:
The connection over which the machine pushes every change of its status and brew profiles. It is connected, lost (it broke, or the machine turned it away only for now, e.g. after too many requests) or refused by the machine.
_Avoid_: SSE, events connection

**Reachability**:
What Home Assistant concludes about its connection to the machine: exactly one of **Online**, **Offline**, **Faulty**, **Refused** or **Locked out**. It is separate from the machine's own status, e.g. idle or brewing.
_Avoid_: Availability, connection state

**Online**:
The **Reachability** of a machine that answers properly, or whose **Grace period** is not over yet.
_Avoid_: Available, connected

**Offline**:
The **Reachability** of a machine that does not answer at all, e.g. because it is switched off at the power switch. A normal state, not an error.
_Avoid_: Unavailable, unreachable

**Faulty**:
The **Reachability** of a machine that answers, but not usably.
_Avoid_: Unavailable, offline

**Refused**:
The **Reachability** of a machine that refuses the **Event stream**. It overrides **Online**, **Offline** and **Faulty** until the machine accepts the stream again.
_Avoid_: Unavailable, rejected

**Locked out**:
The **Reachability** of a machine that rejects the API token or presents another certificate than the **Trusted certificate**. It overrides all others until the user authenticates again.
_Avoid_: Unauthorized, refused

**Grace period**:
The time a **Reachability** is kept although there is doubt about it, e.g. after the **Event stream** was lost or a refresh failed.
_Avoid_: Timeout, tolerance

**Active profile**:
The brew profile the machine brews the next shot with.
_Avoid_: Selected profile, current profile

**Browsing**:
Narrowing the brew profiles by roaster and coffee, without changing the machine. It starts over at the **Active profile** whenever that changes.
_Avoid_: Selecting, filtering

**Presented certificate**:
The certificate a machine shows when it is contacted, before it is trusted.
_Avoid_: Fetched certificate, new certificate

**Trusted certificate**:
The only certificate Home Assistant accepts from the machine of an entry. It was signed by MARO or confirmed by the user.
_Avoid_: Stored certificate, pinned certificate, known certificate

**Machine ID**:
The permanent name a machine gives itself, e.g. maro-1234. It alone decides whether two machines are the same one; their certificates do not, as machines may share one.
_Avoid_: Serial number, host name, unique id

**Announced ID**:
The **Machine ID** as a machine announces it in the network, before it can be asked. If the announcement was renamed because of a conflict, e.g. to maro-1234 #2, the **Machine ID** counts as unknown. It never counts for an **Address** the user entered.
_Avoid_: Discovered ID, service name

**Reported ID**:
The **Machine ID** as the machine itself answers it once it accepted the API token. It overrides the **Announced ID**.
_Avoid_: Real ID, confirmed ID

**Address**:
The host name or IP address a machine was last found at. It may change or pass to another machine, so it only hints at which machine it is as long as a **Machine ID** is unknown.
_Avoid_: Identity, location

**Duplicate**:
An entry for a machine that already has another entry, left behind by an older version. It keeps working at its **Address**, without a **Machine ID** of its own, but no new one may be created.
_Avoid_: Copy, second entry
