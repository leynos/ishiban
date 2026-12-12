Feature: Read-only GitHub Issue-to-Prompt Studio
  As an Ishiban operator
  I want to browse cached GitHub issues and Lody dispatch catalogues
  So that I can draft invariant-aware agent prompts without hitting personal GitHub quotas

  Scenario: Cached open issues and CodeRabbit combined prompts load via GitHub App
    Given an isolated observatory state, config, and cache directory
    And the GitHub App installation serves repository "leynos/ishiban" with an open issue and CodeRabbit combined prompt
    When the studio requests issues for "leynos/ishiban" and opens the issue detail
    Then the API returns the cached issue with extracted CodeRabbit prompt markdown
    And the observation journal cursor remains unchanged
    And no private key or installation token bytes appear in the cache database or logs

  Scenario: Upstream rate limit serves stale cached issues with degraded freshness
    Given an isolated observatory state, config, and cache directory
    And cached issues already exist for "leynos/ishiban"
    And the GitHub App transport returns a primary rate limit refusal on refresh
    When the studio forces an issue refresh for "leynos/ishiban"
    Then the API returns HTTP 200 with freshness "stale" and error category "rate_limited"
    And the cached issue list remains intact
