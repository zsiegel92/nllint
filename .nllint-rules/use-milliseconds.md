Use milliseconds (instead of seconds, minutes, or hours) in the codebase.
---
Anywhere the code refers to a duration time programatically, milliseconds should be used. Native time delta objects are fine; `Date` and `datetime` objects etc. are fine.