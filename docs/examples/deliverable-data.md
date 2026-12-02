# plain: Fictional support inbox · eight weeks | Replies are *twice* as fast; one region still misses.

Europe's median first reply fell from 9.0 hours to 3.9. All figures on this example page are invented.

```trend lines
week | Americas | Europe | Asia-Pacific
1 | 8.1 h | 9.0 h | 12.4 h
2 | 7.9 h | 8.6 h | 12.0 h
3 | 8.0 h | 8.8 h | 12.9 h
4 | 6.1 h | 7.0 h | 11.8 h
5 | 5.0 h | 5.9 h | 11.1 h
6 | 4.2 h | 5.0 h | 10.6 h
7 | 3.6 h | 4.3 h | 10.9 h
8 | 3.1 h | 3.9 h | 10.2 h
```

## bad: Refunds | Team's estimate exceeds the target; its range crosses it.

```range target 3%
Starter | 2.1% (1.2 to 3.4)
bad: Team | 4.6% (2.9 to 6.8)
Business | 1.4% (0.3 to 3.9)
good: Annual | 0.8% (0.2 to 2.1)
```

## warn: The promise | First reply inside 8 working hours, by region.

```table
Region | Promise | Inside 8 h | Cover
Americas | good: Kept | 97% | 3 people
Europe | good: Kept | 94% | 2 people
bad: Asia-Pacific | bad: Missed | 71% | 1 person
Weekend | warn: Partly | 85% | Saturday only
```

```meter
good: Americas | 97%
good: Europe | 94%
bad: Asia-Pacific | 71% | one person covering
warn: Weekend | 85% | Saturday fine, Sunday not
```

## plain: What came in | Login trouble is the largest source of tickets.

```bars stacked
kind | Mon | Tue | Wed | Thu
Login trouble | 6 | 5 | 7 | 46
Billing question | 11 | 9 | 12 | 9
Bug report | 8 | 10 | 9 | 11
How-do-I | 7 | 8 | 6 | 8
```

```bars grouped
kind | Last week | This week
Login trouble | 21 | 64
Billing question | 44 | 41
Bug report | 35 | 38
How-do-I | 31 | 29
```

## bad: Thursday | The login outage, start to finish.

```timeline
09:12 | First ticket | login codes not arriving
warn: 09:40 | Twenty tickets | notice posted
bad: 10:05 | Cause found | the text-message provider was rejecting our sender name
10:50 | Switched to the backup provider
good: 11:30 | Tickets stopped
plain: Friday | Re-register sender name | planned, not yet done
```

## plain: The move | Storage move, where it stands.

```meter
Buckets moved | 14 of 20
good: File counts match | 14 of 14
warn: Checksums match | 13 of 14 | one bucket still being checked
bad: App links updated | 11 of 14 | 3 still point at the old region
```

```meter rank
Reply time among peers | 12th of 40
bad: Refund rate among peers | 31st of 40
```

```bars stacked
what | Media | Analytics | Backups | Other
GB moved | 910 | 520 | 260 | 150
```

```range
p50 to p95 reply, Americas | 1.2 h to 6.5 h
p50 to p95 reply, Europe | 1.9 h to 7.4 h
bad: p50 to p95 reply, Asia-Pacific | 6.0 h to 19.5 h
```
