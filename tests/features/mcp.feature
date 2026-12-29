Feature: Local MCP edits respect the operator's latest changes
  Scenario: A browser edit wins before the agent saves
    Given the agent reads a task on the local board
    When the operator changes its note before the agent submits a status
    Then the agent sees a conflict and the operator's note survives
