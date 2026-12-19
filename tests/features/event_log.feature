Feature: Collector-owned session chronology

  Scenario: A returning operator pages through the offline mirror
    Given the collector indexed many sessions while the browser was closed
    When an operator reads two pages after the collector stops
    Then the pages contain every session once in reverse observation order
