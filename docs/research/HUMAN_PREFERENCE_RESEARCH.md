# Human preference: what the science supports, and what Muse can infer

This document asks how people form, express and change tastes, and which parts of that can be
inferred from the behaviour Muse sees: plays, progress, completions, ratings, skips, searches,
watchlists and chats. For each question the answer is split into **what research
supports**, **what Muse can observe** and **what Muse must not pretend to know**. Full
references are in [`ACADEMIC_RESEARCH.md`](ACADEMIC_RESEARCH.md#references).

The single most important conclusion: **behaviour measures choice, not experience.** Every
other design decision follows from taking that seriously.

## 1. What makes a person like something?

**Research.**
* *Wanting is not liking.* Neuroscience separates incentive salience ("wanting", which drives
  approach and consumption and is dopamine-dependent) from hedonic impact ("liking") (Berridge &
  Robinson 1998). They can come apart. Habitual or compulsive consumption can continue after
  enjoyment has gone. Economics draws the same line between *decision utility* (what choice
  reveals) and *experienced utility* (Kahneman, Wakker & Sarin 1997). People also mispredict
  what they will enjoy.
* *Familiarity and novelty pull in opposite directions.* Mere exposure raises liking (Zajonc
  1968), up to a point. Berlyne (1970) describes an inverted U: preference rises with novelty
  and complexity, then falls once a stimulus is too unfamiliar to process. In music, liking
  follows repeated exposure and then satiates. The best recommendation is often "familiar
  enough to process, new enough to reward".
* *Prediction and surprise.* Reward responses track prediction error (Schultz, Dayan &
  Montague 1997). Pleasure in music comes partly from expectations being both confirmed and
  violated. So a pure similarity engine optimises for the confirmed half.
* *Taste has a social side.* Others' choices shape what people like, measurably
  (Salganik, Dodds & Watts 2006). Taste also signals identity (Bourdieu 1984). Over recent
  decades, high-status taste has become "omnivorous" breadth rather than snobbish exclusion
  (Peterson & Kern 1996).

**What Muse can observe.** Choice (play), persistence (progress, completion, repeat), explicit
judgement (ratings, thumbs, "not for me") and answers to its questions. It can't observe
hedonic experience directly.

**Implications.**
* Treat completion as weak, person-dependent evidence of liking (in the simulation,
  P(like | completed) was 0.49–0.82). Treat explicit judgements as much stronger. The belief
  model's precision weighting does exactly this.
* Similarity explains part of liking. Cross-genre attributes such as complexity, darkness and
  pace explain another part, and they are what a cluster model can't see (§2).
* Novelty should be *directed*: one step beyond an interest's edge, where processing is still
  easy. Muse's existing "stretch" band is a correct operationalisation of Berlyne's inverted U.

## 2. How do interests relate?

**Research.** Media preferences are not a flat list of genres. Factor analyses of music taste
find a small number of underlying dimensions that cut across genres. Rentfrow & Gosling (2003)
found four; the MUSIC model (Rentfrow, Goldberg & Levitin 2011) has five: mellow,
unpretentious, sophisticated, intense, contemporary. These dimensions are better described by
attributes of the sound and its emotional character than by genre labels. They correlate with
personality traits such as openness. Similar structure appears in film and TV preferences, for
example a liking for complexity or dark themes that spans genres.

**What Muse can observe.** Titles' positions in an embedding built from documents that include
LLM tone and theme descriptors ("slow-burn, bleak, cerebral"), CLAP audio embeddings for music,
and exact tags.

**Can latent preferences be discovered without explicit feedback?** Partly, and testably. A
*preference direction* in embedding space is a linear model of preference on the centred
embedding. It finds the shared reason when that reason is visible in the embedding. In the
synthetic test, a person who likes "cerebral" titles in two genres gets a correct ranking of
cerebral titles in a third genre they never touched (`tests/test_belief.py`). On attribute-driven
people this was +0.10–0.12 nDCG over genre clusters. Limits: it only finds attributes the
content embedding encodes, and with positive-only evidence a "direction" can be confounded with
"what I happened to be exposed to".

**What Muse must not claim.** That a discovered direction *is* a psychological trait. It is a
statistical regularity in this person's choices. Explanations should say "you've liked several
slow, cerebral titles across genres", not "you are an intellectual".

## 3. Why do people consume things?

**Research.** Uses-and-gratifications research (Katz, Blumler & Gurevitch 1973) lists distinct
motives: entertainment, information, social integration, escapism, identity, companionship.
Mood-management theory (Zillmann 1988) finds people choose media to regulate mood: stressed
people pick calming content, bored people pick arousing content. Entertainment research
distinguishes *hedonic* enjoyment (pleasure) from *eudaimonic* appreciation (meaning, being
moved) (Oliver & Raney 2011). A sad, demanding film can be deeply valued without being
"enjoyed".

**What Muse can and can't infer.**

| motive | observable proxy | confidence |
|---|---|---|
| deliberate choice vs. background | completion while other events interleave; music with no skips over hours; daypart | moderate for music, low for video |
| habit | same title or interest, same daypart, high regularity | moderate (rhythms model) |
| curiosity / sampling | early abandon of an unfamiliar region, a single play far from all interests | moderate |
| comfort / re-watching | ACT-R activation of loved titles (`reconsume.py`) | moderate |
| information / education | searches and chats co-occurring with documentaries | low |
| emotional regulation | mood of the content vs. time and day, explicit mood requests | **low**: don't infer, ask |
| social | household co-viewing, group sessions | only where the group feature is used |

**Implications.** Muse already has the right instrument for the low-confidence rows: the
question queue, plus explicit mood requests. The principle: **infer only motives with a
behavioural signature; ask about the rest, or let people state them (mood mode).** Don't
invent psychological certainty from weak evidence. Above all, don't label people's emotional
states from viewing patterns.

## 4. How does taste change?

**Research.**
* *Stable core, moving surface.* Broad preference dimensions are relatively stable in adults.
  Specific interests come and go. Taste is partly *constructed* while choosing (Lichtenstein &
  Slovic 2006), and initial anchors shape later preferences (Ariely, Loewenstein & Prelec
  2003). So early recommendations help *form* taste, not just reveal it.
* *Satiation and variety-seeking.* Repeated consumption reduces enjoyment, which recovers with
  time (McAlister & Pessemier 1982). People choose variety even when it lowers their total
  enjoyment (Ratner, Kahn & Kahneman 1999). Boredom follows intense consumption (Kapoor et al.
  2015).
* *Repeat consumption* follows recency and frequency (Anderson et al. 2014). ACT-R base-level
  activation predicts music relistening (Reiter-Haas et al. 2021).

**Can Muse recognise a new interest, a fading one, temporary exposure?**

| question | signal | current method | gap |
|---|---|---|---|
| new interest forming | rising short/long rate ratio of an interest *with* completions and positive judgements | lifecycle labels | no false-alarm control; use change-point detection (Adams & MacKay 2007) |
| temporary exposure vs. real development | an exposure followed by *self-initiated* returns (searches, organic picks) vs. only accepted recommendations | not distinguished | split provenance: organic vs. recommended consumption |
| fading | falling rate *plus* declining engagement quality (abandons) | satiation + lifecycle | as above |
| obsession ending | intense bucket followed by abandons | satiation | obsession person type: the evolution features don't yet beat a mean vector here (0.630 vs 0.671) |

The provenance gap matters. Consuming what was recommended is weaker evidence of a real
preference than seeking something out. Exposure itself creates liking (mere exposure) and
anchoring. A recommender that counts its own suggestions as revealed taste can manufacture
the taste it then "discovers" (Chaney, Stewart & Engelhardt 2018). Muse logs impressions, so it
can tell the two apart.

## 5. What makes a recommendation satisfying?

**Research.** Accuracy is not enough (McNee, Riedl & Konstan 2006). User-centric evaluation
frameworks find perceived quality depends on accuracy, diversity, novelty, explanation,
control and trust (Pu, Chen & Hu 2011; Knijnenburg et al. 2012). Topic diversification makes
lists *less* accurate yet *more* satisfying (Ziegler et al. 2005). Serendipity combines
relevance with unexpectedness (Ge et al. 2010; Kotkov et al. 2016). Explanations increase trust
when they are honest about uncertainty (Tintarev & Masthoff 2012).

**What the experiments add.** Muse's calibrated, redundancy-penalised lists cost no accuracy and
add a lot of diversity and serendipity compared with a mean vector. Exploration as currently
configured costs list satisfaction and pays back only when taste changes abruptly. Satisfying
discovery is *directed*, *explained* and *rare enough not to cost trust*.

## Design principles that follow

1. **Separate choice from experience.** Model what people do and what they say as different
   observations of one latent preference, with different reliabilities. *Done*: belief
   precision.
2. **Old evidence becomes uncertain, not wrong.** *Done* in the belief; still pending in tags
   and anchors.
3. **Represent reasons, not only regions.** Preference directions alongside clusters.
   *Measured*; per-person selection is still open.
4. **Distinguish provenance.** Organic vs. recommended consumption, and exposure vs. choice.
   *Proposed*.
5. **Ask where behaviour is silent.** Motives, moods, "why did you stop". *Exists*: the
   question queue. Extend it to satisfaction with consumed recommendations.
6. **Novelty one step at a time.** *Exists*: the stretch band. Exploration should be adaptive,
   not a fixed tax. *Proposed*.
7. **Never label the person.** Explanations describe the evidence ("several slow, cerebral
   titles"), not the psyche.
