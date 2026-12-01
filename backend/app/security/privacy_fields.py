"""Approved top-level fields of case-scoped workspace records.

These lists cover the business contract and the server-side view builders.
Nested medical values still require the collection's functional permission.
"""

from app.security.privacy import project_fields

_COMMON_FIELDS = frozenset({"id", "createdAt", "updatedAt", "version"})
_DECLARED_FIELDS = {
    "esrsById": """
        practiceScenario veteranId receivedAt dueAt contentionIds evidenceDocumentIds
        priority intakeStatus
        assignedTeamId externalState sourceReference receiptStatus receiptReference aepRecordedAt
        workflowClosedAt workflowDisposition closureNote schedulingProgram isSimulated esrType
        linkedOriginalEsrId childReworkEsrIds esrCompletionStatus reworkDetails
        stageTimestamps esrId
        esrReference reference status examManagement specialInstructions triageProcessing
        submittedAt
        vaReviewStatus vaInstructions serviceBranch benefitProgram travelLimitMiles evidenceReview
        medicalTriage veteranRecordId
    """,
    "veteransById": """
        displayName initials claimIdentifier serviceGroup homeFacilityId city stateCode
        accessibilityNeeds
        communicationOptIns reserveSchedulingAllowed examinerPreference
        representativeReference postalCode
        travelLimitMiles
    """,
    "contentionsById": """
        esrId title diagnosticCode evidenceDocumentIds examinationRequirementIds status
        clarificationReason
        clarificationResponse reviewerRationale simulatedDisposition simulatedDispositionNote
        specialInstructions requestedDbqTypes requestedDiagnostics endProductCode
        serviceConnectionType
    """,
    "examinationRequirementsById": """
        esrId contentionIds title examinationType requiredSpecialties requiredCredentials
        permittedModalities requestedDbqTypes dbqCatalogReferences requestedDiagnostics
        selectedModality
        dbqIds diagnosticOrderIds status reviewerRationale
    """,
    "examinationsById": """
        esrId requirementIds contentionIds requiredDbqIds examinerId appointmentIds
        diagnosticOrderIds
        status assignedAt
    """,
    "appointmentsById": """
        esrId examinationId examinerId examinerName facilityId startsAt endsAt modality status
        accessibilityNeeds confirmationNote history localLogistics outreachWindowOpenedAt
        schedulingMethod
        localNotification facilityName
    """,
    "examinersById": """
        practiceOnly displayName sex specialties credentials training facilityIds availableSlots
        supportedExamTypes permittedModalities eligible restrictionReasons serviceGroups status
    """,
    "facilitiesById": """
        name city stateCode postalCode latitude longitude accessibilityFeatures serviceGroups status
    """,
    "dbqsById": """
        examinationId esrId contentionIds formType formVersion catalogReference values versionIds
        currentVersionId status validationErrors localReviewState reviewerId reviewedAt
        signedVersionId
        localAttestation uploadedDbqDocument validationAlerts draftMedicalReview
    """,
    "dbqVersionsById": """
        dbqId versionNumber formVersion values authoredBy changeSummary createdFor
        uploadedDbqDocument
    """,
    "diagnosticOrdersById": """
        esrId examinationId requirementId orderType status required sourceReference
        exception resultIds
        testName
    """,
    "diagnosticResultsById": """
        esrId orderId examinationId summary sourceReference reportedFlag reviewedBy
        containsRestrictedRawMaterial classificationUncertain privacyQuarantined quarantineStorage
        quarantineRetentionYears quarantinedAt reviewedAt uploadedDocument uploadedDocumentId
    """,
    "evidenceDocumentsById": """
        aiContentStatus
        esrId title category sourceReference sourceHash security administrativeOnly pageCount
        classifiedPageCount unreadablePageCount classificationStatus contentionIds syntheticExcerpts
        sections quality extractedData processing isDuplicate duplicateOf wrongPatient isUnreadable
        documentType sourceType
    """,
    "intakeExceptionsById": """
        esrId documentId duplicateOfDocumentId kind title detail sourceReference status resolution
    """,
    "communicationsById": """
        esrId appointmentId channel direction recipient summary outcome actorId
    """,
    "outreachAttemptsById": """
        esrId appointmentId attemptNumber channel attemptedAt voicemail outcome note actorId
    """,
    "qaReviewsById": """
        esrId dbqId versionId reviewerId findingIds status reviewerComment approvedAt
        checks isVaReportFix
        vaFixNote quarantinedPrivacyFiles aiAudit evidenceCoverage ruleVersion evidenceDigest
        approvedEvidenceDigest isStale staleReason staleAt manualAiOverride qaProcessing
        signingClinicianId
    """,
    "qaFindingsById": """
        esrId qaReviewId dbqId ruleId ruleVersion contractReference sectionReference
        issueCategory severity
        title supportingEvidenceIds sourceIds citedSources reviewerId status comments
        resolutionHistory
        origin checkKey versionId
    """,
    "correctionRequestsById": """
        esrId dbqId qaReviewId findingIds assignedTo requestedBy status requestComment history
    """,
    "resultsPackagesById": """
        esrId dbqIds diagnosticResultIds qaApprovalIds validationStatus preparationStatus
        externalState
        blockingReasons versionNumber simulatedResponse simulatedResponseNote
        preparedManifest submissions
        contentionDeliveries uploadedDocumentKeys isStale staleReason evidenceDigest rulesVersion
        esrCompletionStatus reconciliationTasks
    """,
    "deliveryEventsById": """
        packageId esrId eventType relatedEventId recordedAt actorId details externalState
    """,
    "aiInsightsById": """
        esrId entityId stage title explanation evidenceDocumentIds rules provenance
        documentReview decision
        decidedBy decidedAt
    """,
    "workItemsById": """
        esrId entityId entityType stage title status priority assignedTo blockingReasons
    """,
    "activitiesById": """
        id esrId entityId entityType action previousStatus newStatus actorId at
        relatedWorkItemId rationale
        note
    """,
    "reworkAnalyticsById": """
        esrId originalEsrId packageId affectedContentionIds affectedDbqIds dbqFormTypes
        vaReworkReason
        reworkCategory deficiencyCategory responsibleStage correctiveAction
        resolutionOutcome aiSuggestion
    """,
    "clinicalFactsById": """
        esrId documentId sourceId contentionId contentionIds text assertion category confidence
        code date sourceReference sourceType page title finding excerpt evidenceDocumentId
        factType normalizedValue sourcePage
    """,
    "triageDossiersByEsrId": """
        esrId status packetsByContentionId overallMedicalSummary summary evidenceDigest digest
        version generatedAt startedAt completedAt updatedAt promptVersion provider model
        staleReason staleAt audit evidenceCoverage processingStatus diagnostics clinicalFacts
        schemaVersion isStale pipelineVersion timing stage2Readiness missingRecords
        sourceDigest ruleVersion aiProvider aiAttempted aiUnavailable caseOverview caseCitations
        distressAlerts programFlags relationshipMap processingAudit contentionsById factCount
    """,
}
RECORD_FIELDS = {
    key: _COMMON_FIELDS | frozenset(fields.split()) for key, fields in _DECLARED_FIELDS.items()
}

_NESTED_FIELDS = {
    "examManagement": frozenset(
        """
        esrId program specialInstructions serviceGroup sourceReference receiptStatus status
        requestType fileType benefitType vaInstructions receivedAt dueAt serviceBranch
    """.split()
    ),
    "practiceScenario": frozenset({"cohort", "requestReference", "name", "exercise"}),
    "security": frozenset({"status", "originalId"}),
    "processing": frozenset(
        """
        provider status aiUnavailable finishedAt summary error retryable
    """.split()
    ),
    "uploadedDbqDocument": frozenset(
        """
        filename originalId sha256 status uploadedAt uploadedBy pageCount previewOnly
    """.split()
    ),
    "uploadedDocument": frozenset({"status", "originalId", "sha256", "previewOnly"}),
}


def project_record(collection: str, record: dict) -> dict:
    fields = RECORD_FIELDS.get(collection, frozenset())
    result = {}
    for key, value in record.items():
        if key not in fields:
            continue
        nested = _NESTED_FIELDS.get(key)
        if nested is not None and isinstance(value, dict):
            value = {field: value[field] for field in nested & value.keys()}
        result[key] = value
    return project_fields(result)
