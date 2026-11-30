# Power of Attorney & Authorized Representation Guide
## For claiming unclaimed property, surplus funds, and excess proceeds

> Guidance compiled for the oneclickpublicrecords pipeline. Program rules change
> and every program enforces its own filing checklist — always verify against
> the specific state/county program before filing (see
> `forms/state_forms_reference.csv` for the official starting point per state).

## The two routes to act for someone else

1. **Power of Attorney (POA)** — a private legal instrument. Works while the
   principal is **living**. Must be:
   - executed by the principal (not the agent),
   - signed before a **notary** in practice (most unclaimed-property programs
     require notarization even where the state statute does not),
   - **specific**: name the principal exactly as the property record shows,
     and grant authority over financial/property transactions. A generic
     blanket POA is a common rejection reason.
   - accompanied by the **agent's own photo ID** (CA, NY, and others require it).

2. **State authorized-representative form** — many programs prefer (or
   effectively require) their own agent authorization instead of a POA:
   California (SCO), Illinois (Treasurer), Texas (Comptroller claim form has an
   agent section), New York (OSC representative form), Florida, Massachusetts,
   and others. **When the program offers its own form, use it** — it avoids
   notary delays and is processed faster.

## Critical rule: a POA dies with the principal

A power of attorney **terminates at the moment the principal dies**. If the
owner is deceased you cannot claim with a POA. The correct instruments are:

- **Executor / administrator** — letters testamentary or letters of
  administration from probate court, attached to the heirship claim; or
- **Small-estate affidavit** — where the estate value is under the state's
  small-estate cap (commonly $25k–$100k; set by state statute); or
- **Heirship affidavit** — some unclaimed-property programs (e.g. Georgia,
  Arkansas) accept a notarized heirship affidavit plus death certificate and
  relationship proof without opening probate at all.

This distinction is the single biggest operational trap in surplus-funds work:
marketing to heirs requires the estate track, not the POA track.

## Statutory (Uniform) POA forms

A majority of states have adopted the Uniform Power of Attorney Act (2006),
which publishes a **statutory POA form** that third parties must accept. Where
a state has UPOAA, the statutory form is the safest document to file with a
claim; where it has not, use an attorney-drafted POA plus the program's own
agent form. Confirm adoption status per state before relying on it.

## Filing checklist (POA route)

1. State/county claim form, completed with the **principal's** details.
2. Notarized POA naming the principal and covering property claims.
3. Agent's government photo ID.
4. Principal's ID or, where the principal cannot produce one, the program's
   alternative-identity instructions.
5. Property identifiers: account/parcel/case number, amount, holder name.
6. W-9 for the payee the program will disburse to (agent-as-payee is rare;
   most programs pay the principal with the agent endorsing).
7. Keep scans of everything; many programs accept portal upload, some
   require mail.

## Where county surplus funds differ

County tax-sale **excess proceeds / overbid refunds** are paid by the **county
treasurer–tax collector**, not the state unclaimed-property office. Counties
issue their own claim forms, require proof of ownership at the sale date
(recorded deed), and enforce short claim windows (e.g. California Revenue &
Taxation Code §4675 — one year from deed recording; Texas Tax Code §34.21
governs claims to the taxing units). POA policy is county-by-county — call the
treasurer. The scraper surfaces the relevant county pages; use
`forms/state_forms_reference.csv` `surplus_funds_notes` as the starting point.
