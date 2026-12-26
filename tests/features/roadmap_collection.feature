Feature: Collect linked roadmaps before a page opens
  Scenario: A push moves the default branch while the page is closed
    Given the collector has a linked repository with a roadmap
    When a GitHub push arrives before the first page request
    Then the page reads the replacement roadmap without contacting GitHub
