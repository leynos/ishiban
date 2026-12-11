Feature: GitHub App installation transport for pull-request lookups

  Scenario: Multi-owner pull requests batch cleanly by installation
    Given a configured GitHub App with installations for owners "leynos" and "df12"
    And pull requests exist across both installations
    When Ishiban reads pull-request metadata for both owners
    Then each GraphQL request uses only the matching installation token
    And pull-request titles and default branches are returned for every repository

  Scenario: Uninstalled repository owner degrades partially without dropping siblings
    Given a configured GitHub App installed only for owner "leynos"
    When Ishiban reads pull-request metadata for "leynos" and uninstalled owner "external"
    Then pull-request metadata for "leynos" is returned
    And the lookup is marked partial
    And no diagnostic warning contains tokens, keys, or repository URLs
