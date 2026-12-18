# Academic research review

For each research direction: the idea, its mathematics, its relevance to Muse, its limits,
whether to implement, and how to test it. The verdicts are grounded in
[`EXPERIMENTS.md`](EXPERIMENTS.md) where an experiment exists. References are at the end. Where
a DOI couldn't be verified, a stable URL or PubMed id is given instead.

Muse is a **single-household** system with tens to thousands of judged titles per person. That
rules out most deep sequential models (DIEN, SASRec, YouTube DNN). They need millions of
interactions, and the repo correctly avoids them. What remains valuable is statistical modelling
that is honest about small, biased data.

## 1. Implicit feedback and preference/confidence separation

**Idea.** Hu, Koren & Volinsky (2008): split implicit data into a binary preference
pᵤᵢ = 1[rᵤᵢ > 0] and a confidence cᵤᵢ = 1 + α rᵤᵢ, and minimise
Σ cᵤᵢ (pᵤᵢ − xᵤᵀyᵢ)² + λ‖·‖². Unobserved items are weak zeros.
**Relevance.** Muse's `signals.py` follows it per title. **Limits.** Confidence is treated as
known and the same for everyone. Unobserved items are assumed to be negatives, which is wrong
for items never exposed. **Verdict.** Kept. The belief model reinterprets confidence as
observation precision, which is its natural Bayesian reading. **Test.** The heteroscedastic vs
homoscedastic ablation: +0.137 nDCG for changing taste.

## 2. Bayesian preference learning with Gaussian processes

**Idea.** Place a GP prior on a latent utility f and observe noisy values or pairwise
comparisons (Chu & Ghahramani 2005; Rasmussen & Williams 2006). The posterior mean and variance
are closed-form under Gaussian noise:
μ(x) = k_xᵀ(K+S)⁻¹y, σ²(x) = k(x,x) − k_xᵀ(K+S)⁻¹k_x.
**Relevance.** It gives calibrated-in-form uncertainty, correct handling of correlated evidence
(through K⁻¹), per-observation reliability (S) and cross-cluster transfer (a linear kernel).
**Limits.** O(n³) in observations, though n ≤ 400 here. With positive-only, self-selected data
the prior mean isn't identifiable, and type-II ML picks poor hyperparameters (measured).
**Verdict.** *Implemented* (`belief.py`) as the source of exploration uncertainty, where it
beat the heuristic in the closed loop. *Not* used as a ranking feature: it didn't improve
ranking on average. Pairwise observations from this-or-that answers are a natural extension
(Chu & Ghahramani's likelihood). **Test.** Offline ablations and the online loop (§4 of
EXPERIMENTS).

## 3. Multi-armed bandits and Thompson sampling

**Idea.** Choose actions to balance information and reward. Thompson sampling draws
θ ~ posterior and acts greedily on the draw (Chapelle & Li 2011; Russo et al. 2018). For linear
payoffs, LinUCB adds α‖x‖_{A⁻¹} to the mean (Li et al. 2010). GP-UCB has regret bounds in terms
of information gain (Srinivas et al. 2010).
**Relevance.** Muse's explore slots use Thompson draws over N(score, σ²). **Limits.** Thompson
sampling is only as good as σ. With the heuristic σ, exploration cost satisfaction without
measured payback. Bandit regret bounds assume a stationary reward and independent rounds, and a
person's taste is neither. **Verdict.** Kept, with GP σ (implemented). **Test.** Online loop.

## 4. Information-directed exploration

**Idea.** Information-directed sampling chooses the action minimising Δ²/g: squared expected
regret over information gain (Russo & Van Roy 2018). Active learning by expected information
gain (BALD, Houlsby et al. 2011) is the pure-information version.
**Relevance.** It replaces the fixed 12.5% with "explore when an explore slot is cheap and
informative". With a GP, the gain of observing x is ½ log(1 + σ²(x)/σ²_noise), available for
free. **Limits.** It needs a regret estimate, the gap to the best exploit item, which the score
provides. It is myopic. **Verdict.** *Worth implementing next.* The experiments show the fixed
share is miscalibrated in both directions. **Test.** Online loop: satisfaction should match
no-explore in stable periods and recovery should match 25% after shifts.

## 5. Counterfactual evaluation and position bias

**Idea.** Logged data is biased by what was shown and where. Inverse propensity scoring
reweights outcomes by 1/P(shown) (Schnabel et al. 2016), and doubly-robust estimators combine
IPS with a model (Dudík, Langford & Li 2011). For position bias, propensities can be estimated
by randomising positions (Joachims, Swaminathan & Schnabel 2017; Wang et al. 2018).
**Relevance.** `learn.py` uses power-law IPS with an assumed η = 0.7. Muse's explore slots
already interleave at varying positions, which is a natural randomisation. **Limits.** IPS has
high variance at small data sizes, and clipping biases it. **Verdict.** Estimate η from
explore-slot positions. Add an offline policy-value estimate before adopting a new ranker, not
just held-out AUC. **Test.** In the simulator, the true η is known (0.7). Check that the
estimate recovers it.

## 6. Feedback loops and homogenisation

**Idea.** Recommenders trained on their own outputs homogenise behaviour and lose utility
(Chaney, Stewart & Engelhardt 2018). Simple loops can degenerate (Jiang et al. 2019).
**Relevance.** Muse counts consumption of recommended titles like organic consumption. In the
online loop, regret rose over time in every strategy. One diagnostic did not support "taking
mediocre recommendations" as the cause. **Verdict.** Track provenance (organic vs.
recommended) and discount recommended consumption as evidence of taste formation. **Test.**
A longer online loop where exposure itself shifts preference (a mere-exposure term), which the
current simulator lacks.

## 7. Multi-interest and hierarchical representations

**Idea.** PinnerSage clusters a user's items and serves medoids (Pal et al. 2020). MIND and
ComiRec learn several user vectors with routing (Li et al. 2019; Cen et al. 2020). On the
sphere, vMF mixtures are the generative counterpart of spherical k-means (Banerjee et al. 2005).
Hierarchical Dirichlet processes let the number of interests grow (Teh et al. 2006).
**Relevance.** Muse uses PinnerSage-style Ward clusters. **Measured.** Clusters give list
diversity, not accuracy, and fail attribute-driven tastes (−0.10 vs. a direction model).
**Verdict.** Keep clusters for retrieval and composition. Add directions for scoring
(stage 2 of the architecture). A full HDP isn't warranted at this data size.

## 8. Latent factors and collaborative filtering

**Idea.** Matrix factorisation (Koren, Bell & Volinsky 2009), probabilistic and Bayesian MF
(Salakhutdinov & Mnih 2008), BPR for implicit pairwise ranking (Rendle et al. 2009).
**Relevance.** Limited. A household is too small for CF. Muse borrows collaborative signal from
TMDB "recommendations" and has household CF. **Verdict.** No new CF model. BPR-style pairwise
loss is a candidate for the ranker re-fit, since impressions are naturally pairwise (picked vs.
shown-and-ignored).

## 9. Temporal dynamics and concept drift

**Idea.** Time-dependent biases and factors (Koren 2009). Drift detection: CUSUM (Page 1954),
ADWIN (Bifet & Gavaldà 2007), surveyed by Gama et al. (2014). Bayesian online change-point
detection maintains a posterior over run length (Adams & MacKay 2007). Discounted dynamic
linear models (West & Harrison 1997).
**Relevance.** Muse's lifecycle and satiation have no false-alarm control. The belief's
"decay inflates noise" is the DLM discounting idea. **Verdict.** Implemented the discounting
(+0.137 on changing taste). Change-point detection per interest is the next step.
**Test.** The changing and obsession person types, measuring time from shift to recovery.

## 10. Calibrated, diverse and serendipitous lists

**Idea.** Calibrated recommendations (Steck 2018), MMR (Carbonell & Goldstein 1998), DPPs
(Wilhelm et al. 2018), topic diversification (Ziegler et al. 2005), and novelty and diversity
metrics (Vargas & Castells 2011). Surveys of beyond-accuracy objectives (Kaminskas & Bridge
2016) and serendipity (Kotkov et al. 2016).
**Relevance.** Muse implements Steck + MMR. **Measured.** +0.17 ILD and +0.018 serendipity at
no accuracy cost against a mean vector. **Verdict.** Keep. The λ's are unvalidated but the
operating point is good.

## 11. Probability calibration

**Idea.** Platt scaling (Platt 1999), ECE (Naeini, Cooper & Hauskrecht 2015), Brier score
(Brier 1950). Modern models are often miscalibrated (Guo et al. 2017).
**Relevance.** GP probabilities are miscalibrated under selection bias (ECE ≈ 0.10).
**Verdict.** Expose probabilities only after a map fitted on outcomes. In production, use the
ranker's logistic link.

## 12. Preference elicitation and conversational recommendation

**Idea.** Pick questions that maximise information (Elahi, Ricci & Rubens 2016). Pairwise
questions learn fast (Christakopoulou, Radlinski & Hofmann 2016). Critiquing (Chen & Pu 2012).
**Relevance.** Muse's question queue is well designed. **Verdict.** Use the GP's posterior
variance to choose this-or-that pairs (maximum expected variance reduction). Add a one-tap
"was this a good recommendation?" question as an independent satisfaction label.

## 13. Cross-domain recommendation

**Idea.** Transfer between domains through shared users, shared content attributes, or a
shared latent space (Cantador et al. 2015; Khan, Ibrahim & Ghani 2017). Audio–text joint
embeddings (CLAP: Elizalde et al. 2023) put sound and words in one space.
**Relevance.** Muse has `taste_from=<domain>` and a combined vector. Its text embeddings of film
and music documents live in one model's space, but nothing guarantees that "dark" in a film
document and "dark" in a track document are close. **Limits.** Without shared users, a learned
cross-domain map needs paired data, and a household has little. **Verdict.** Transfer through
*named attributes*, not raw vectors (architecture, stage 5).

## References

Adams, R. P., & MacKay, D. J. C. (2007). Bayesian online changepoint detection. arXiv:0710.3742.
Anderson, A., Kumar, R., Tomkins, A., & Vassilvitskii, S. (2014). The dynamics of repeat consumption. *WWW 2014*. doi:10.1145/2566486.2568018
Ariely, D., Loewenstein, G., & Prelec, D. (2003). "Coherent arbitrariness": Stable demand curves without stable preferences. *Quarterly Journal of Economics* 118(1), 73–106.
Banerjee, A., Dhillon, I. S., Ghosh, J., & Sra, S. (2005). Clustering on the unit hypersphere using von Mises-Fisher distributions. *JMLR* 6, 1345–1382.
Berlyne, D. E. (1970). Novelty, complexity, and hedonic value. *Perception & Psychophysics* 8, 279–286.
Berridge, K. C., & Robinson, T. E. (1998). What is the role of dopamine in reward: hedonic impact, reward learning, or incentive salience? *Brain Research Reviews* 28(3), 309–369. PMID 9858756.
Bifet, A., & Gavaldà, R. (2007). Learning from time-changing data with adaptive windowing. *SIAM SDM 2007*.
Bourdieu, P. (1984). *Distinction: A Social Critique of the Judgement of Taste*. Harvard University Press.
Brier, G. W. (1950). Verification of forecasts expressed in terms of probability. *Monthly Weather Review* 78(1), 1–3.
Cantador, I., Fernández-Tobías, I., Berkovsky, S., & Cremonesi, P. (2015). Cross-domain recommender systems. In *Recommender Systems Handbook*, 2nd ed., Springer.
Carbonell, J., & Goldstein, J. (1998). The use of MMR, diversity-based reranking for reordering documents and producing summaries. *SIGIR 1998*.
Cen, Y., et al. (2020). Controllable multi-interest framework for recommendation. *KDD 2020*. arXiv:2005.09347.
Chaney, A. J. B., Stewart, B. M., & Engelhardt, B. E. (2018). How algorithmic confounding in recommendation systems increases homogeneity and decreases utility. *RecSys 2018*. doi:10.1145/3240323.3240370
Chapelle, O., & Li, L. (2011). An empirical evaluation of Thompson sampling. *NeurIPS 2011*.
Chen, L., & Pu, P. (2012). Critiquing-based recommenders: survey and emerging trends. *User Modeling and User-Adapted Interaction* 22, 125–150.
Christakopoulou, K., Radlinski, F., & Hofmann, K. (2016). Towards conversational recommender systems. *KDD 2016*.
Chu, W., & Ghahramani, Z. (2005). Preference learning with Gaussian processes. *ICML 2005*. doi:10.1145/1102351.1102369
Dudík, M., Langford, J., & Li, L. (2011). Doubly robust policy evaluation and learning. *ICML 2011*. arXiv:1103.4601.
Efron, B., & Tibshirani, R. J. (1993). *An Introduction to the Bootstrap*. Chapman & Hall.
Elahi, M., Ricci, F., & Rubens, N. (2016). A survey of active learning in collaborative filtering recommender systems. *Computer Science Review* 20, 29–50.
Elizalde, B., Deshmukh, S., Al Ismail, M., & Wang, H. (2023). CLAP: Learning audio concepts from natural language supervision. *ICASSP 2023*.
Gama, J., Žliobaitė, I., Bifet, A., Pechenizkiy, M., & Bouchachia, A. (2014). A survey on concept drift adaptation. *ACM Computing Surveys* 46(4). doi:10.1145/2523813
Ge, M., Delgado-Battenfeld, C., & Jannach, D. (2010). Beyond accuracy: evaluating recommender systems by coverage and serendipity. *RecSys 2010*. https://web-ainf.aau.at/pub/jannach/files/Conference_RecSys2010.pdf
Guo, C., Pleiss, G., Sun, Y., & Weinberger, K. Q. (2017). On calibration of modern neural networks. *ICML 2017*. arXiv:1706.04599.
Hanley, J. A., & McNeil, B. J. (1982). The meaning and use of the area under a receiver operating characteristic (ROC) curve. *Radiology* 143(1), 29–36.
Houlsby, N., Huszár, F., Ghahramani, Z., & Lengyel, M. (2011). Bayesian active learning for classification and preference learning. arXiv:1112.5745.
Hu, Y., Koren, Y., & Volinsky, C. (2008). Collaborative filtering for implicit feedback datasets. *ICDM 2008*. doi:10.1109/ICDM.2008.22
Ibrahim, J. G., & Chen, M.-H. (2000). Power prior distributions for regression models. *Statistical Science* 15(1), 46–60.
Jiang, R., Chiappa, S., Lattimore, T., György, A., & Kohli, P. (2019). Degenerate feedback loops in recommender systems. *AIES 2019*. arXiv:1902.10730.
Joachims, T., Swaminathan, A., & Schnabel, T. (2017). Unbiased learning-to-rank with biased feedback. *WSDM 2017*. arXiv:1608.04468.
Kahneman, D., Wakker, P. P., & Sarin, R. (1997). Back to Bentham? Explorations of experienced utility. *Quarterly Journal of Economics* 112(2), 375–405. doi:10.1162/003355397555235
Kaminskas, M., & Bridge, D. (2016). Diversity, serendipity, novelty, and coverage: a survey and empirical analysis of beyond-accuracy objectives in recommender systems. *ACM TiiS* 7(1).
Kapoor, K., Subbian, K., Srivastava, J., & Schrater, P. (2015). Just in time recommendations: modeling the dynamics of boredom in activity streams. *WSDM 2015*.
Katz, E., Blumler, J. G., & Gurevitch, M. (1973). Uses and gratifications research. *Public Opinion Quarterly* 37(4), 509–523.
Khan, M. M., Ibrahim, R., & Ghani, I. (2017). Cross domain recommender systems: a systematic literature review. *ACM Computing Surveys* 50(3).
Knijnenburg, B. P., Willemsen, M. C., Gantner, Z., Soncu, H., & Newell, C. (2012). Explaining the user experience of recommender systems. *UMUAI* 22, 441–504.
Koren, Y. (2009). Collaborative filtering with temporal dynamics. *KDD 2009*. doi:10.1145/1557019.1557072
Koren, Y., Bell, R., & Volinsky, C. (2009). Matrix factorization techniques for recommender systems. *IEEE Computer* 42(8), 30–37.
Kotkov, D., Wang, S., & Veijalainen, J. (2016). A survey of serendipity in recommender systems. *Knowledge-Based Systems* 111, 180–192.
Li, C., et al. (2019). Multi-interest network with dynamic routing for recommendation at Tmall. *CIKM 2019*. arXiv:1904.08030.
Li, L., Chu, W., Langford, J., & Schapire, R. E. (2010). A contextual-bandit approach to personalized news article recommendation. *WWW 2010*. doi:10.1145/1772690.1772758
Lichtenstein, S., & Slovic, P. (Eds.) (2006). *The Construction of Preference*. Cambridge University Press.
Marlin, B. M., & Zemel, R. S. (2009). Collaborative prediction and ranking with non-random missing data. *RecSys 2009*. doi:10.1145/1639714.1639717
McAlister, L., & Pessemier, E. (1982). Variety seeking behavior: an interdisciplinary review. *Journal of Consumer Research* 9(3), 311–322.
McNee, S. M., Riedl, J., & Konstan, J. A. (2006). Being accurate is not enough: how accuracy metrics have hurt recommender systems. *CHI 2006 Extended Abstracts*.
Naeini, M. P., Cooper, G. F., & Hauskrecht, M. (2015). Obtaining well calibrated probabilities using Bayesian binning. *AAAI 2015*.
Oliver, M. B., & Raney, A. A. (2011). Entertainment as pleasurable and meaningful. *Journal of Communication* 61(5), 984–1004.
Page, E. S. (1954). Continuous inspection schemes. *Biometrika* 41(1/2), 100–115.
Pal, A., et al. (2020). PinnerSage: multi-modal user embedding framework for recommendations at Pinterest. *KDD 2020*. arXiv:2007.03634.
Peterson, R. A., & Kern, R. M. (1996). Changing highbrow taste: from snob to omnivore. *American Sociological Review* 61(5), 900–907.
Platt, J. (1999). Probabilistic outputs for support vector machines and comparisons to regularized likelihood methods. In *Advances in Large Margin Classifiers*, MIT Press.
Pu, P., Chen, L., & Hu, R. (2011). A user-centric evaluation framework for recommender systems. *RecSys 2011*.
Rasmussen, C. E., & Williams, C. K. I. (2006). *Gaussian Processes for Machine Learning*. MIT Press. http://gaussianprocess.org/gpml/
Ratner, R. K., Kahn, B. E., & Kahneman, D. (1999). Choosing less-preferred experiences for the sake of variety. *Journal of Consumer Research* 26(1), 1–15.
Reiter-Haas, M., et al. (2021). Predicting music relistening behavior using the ACT-R framework. *RecSys 2021*. arXiv:2108.02138.
Rendle, S., Freudenthaler, C., Gantner, Z., & Schmidt-Thieme, L. (2009). BPR: Bayesian personalized ranking from implicit feedback. *UAI 2009*. arXiv:1205.2618.
Rentfrow, P. J., & Gosling, S. D. (2003). The do re mi's of everyday life. *Journal of Personality and Social Psychology* 84(6), 1236–1256.
Rentfrow, P. J., Goldberg, L. R., & Levitin, D. J. (2011). The structure of musical preferences: a five-factor model. *Journal of Personality and Social Psychology* 100(6), 1139–1157.
Russo, D., & Van Roy, B. (2018). Learning to optimize via information-directed sampling. *Operations Research* 66(1), 230–252. doi:10.1287/opre.2017.1663
Russo, D., Van Roy, B., Kazerouni, A., Osband, I., & Wen, Z. (2018). A tutorial on Thompson sampling. *Foundations and Trends in Machine Learning* 11(1). arXiv:1707.02038.
Salakhutdinov, R., & Mnih, A. (2008). Bayesian probabilistic matrix factorization using Markov chain Monte Carlo. *ICML 2008*.
Salganik, M. J., Dodds, P. S., & Watts, D. J. (2006). Experimental study of inequality and unpredictability in an artificial cultural market. *Science* 311(5762), 854–856.
Schnabel, T., Swaminathan, A., Singh, A., Chandak, N., & Joachims, T. (2016). Recommendations as treatments: debiasing learning and evaluation. *ICML 2016*, PMLR 48:1670–1679. arXiv:1602.05352.
Schultz, W., Dayan, P., & Montague, P. R. (1997). A neural substrate of prediction and reward. *Science* 275(5306), 1593–1599.
Srinivas, N., Krause, A., Kakade, S., & Seeger, M. (2010). Gaussian process optimization in the bandit setting: no regret and experimental design. *ICML 2010*. arXiv:0912.3995.
Steck, H. (2018). Calibrated recommendations. *RecSys 2018*. doi:10.1145/3240323.3240372
Teh, Y. W., Jordan, M. I., Beal, M. J., & Blei, D. M. (2006). Hierarchical Dirichlet processes. *JASA* 101(476), 1566–1581.
Tintarev, N., & Masthoff, J. (2012). Evaluating the effectiveness of explanations for recommender systems. *UMUAI* 22, 399–439.
Vargas, S., & Castells, P. (2011). Rank and relevance in novelty and diversity metrics for recommender systems. *RecSys 2011*.
Wang, X., Golbandi, N., Bendersky, M., Metzler, D., & Najork, M. (2018). Position bias estimation for unbiased learning to rank in personal search. *WSDM 2018*.
West, M., & Harrison, J. (1997). *Bayesian Forecasting and Dynamic Models*, 2nd ed. Springer.
Wilhelm, M., et al. (2018). Practical diversified recommendations on YouTube with determinantal point processes. *CIKM 2018*. doi:10.1145/3269206.3272018
Zajonc, R. B. (1968). Attitudinal effects of mere exposure. *Journal of Personality and Social Psychology* 9(2), 1–27.
Ziegler, C.-N., McNee, S. M., Konstan, J. A., & Lausen, G. (2005). Improving recommendation lists through topic diversification. *WWW 2005*.
Zillmann, D. (1988). Mood management through communication choices. *American Behavioral Scientist* 31(3), 327–340.
