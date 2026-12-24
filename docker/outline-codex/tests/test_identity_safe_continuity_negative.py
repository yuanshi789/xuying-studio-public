"""Independent contract negatives; all verdicts use invented fixture people."""
from copy import deepcopy
import unittest

import test_identity_safe_continuity as fixtures
import desktop_identity_safe_continuity as continuity
import validation as v


class SafeContinuityNegativeTests(unittest.TestCase):
    def setUp(self):
        self.inputs=fixtures.fixture()
        self.candidate=continuity.build_candidate(**self.inputs)

    def rebind_sources(self):
        for side in ('previous','target'):
            self.inputs[side+'_receipt']['observationSha256']=v.digest(self.inputs[side+'_source'])
        self.inputs['body_checkpoint']['receipt']['sourceRecovery']['sourceObservationSha256']=v.digest(self.inputs['target_source'])

    def test_completion_receipt_cannot_use_derived_or_incomplete_body(self):
        changes=[('callResultSha256','0'*64),('nativeReceiptSHA256','missing'),
            ('candidateCount',2),('profile','other-profile')]
        for key,value in changes:
            with self.subTest(field=key):
                self.inputs=fixtures.fixture();self.inputs['body_checkpoint']['session'][key]=value
                with self.assertRaises(ValueError):continuity.build_candidate(**self.inputs)

    def test_target_source_receipt_and_safe_recovery_must_bind_same_actual_source(self):
        self.inputs['target_source']['persons'][0]['description']+='穿红色外套。'
        self.inputs['target_receipt']['observationSha256']=v.digest(self.inputs['target_source'])
        with self.assertRaises(ValueError):continuity.build_candidate(**self.inputs)

    def test_duplicate_previous_name_rows_are_ambiguous(self):
        self.inputs['previous_source']['persons'].append(deepcopy(self.inputs['previous_source']['persons'][0]))
        self.rebind_sources()
        self.assertIsNone(continuity.build_candidate(**self.inputs))

    def test_visual_label_not_present_in_target_person_source_cannot_be_elected(self):
        self.inputs['target_source']['persons']=[]
        self.rebind_sources()
        self.assertIsNone(continuity.build_candidate(**self.inputs))

    def test_previous_name_must_have_direct_not_uncertain_evidence(self):
        for person in self.inputs['previous_source']['persons']:
            person['nameEvidence']='疑似'+person['name']+'，无法确定姓名。'
        self.rebind_sources()
        self.assertIsNone(continuity.build_candidate(**self.inputs))

    def test_valid_quotes_for_different_person_cannot_prove_selected_person(self):
        raw=fixtures.verdict(self.candidate)
        first=raw['decisions'][0]
        first['sourcePersonId']=next(row['sourcePersonId'] for row in self.candidate['candidatePersons']
            if row['sourcePersonId']!=first['sourcePersonId'])
        with self.assertRaises(ValueError):continuity.validate_response(raw,self.candidate,**self.inputs)

    def test_duplicate_blank_unknown_or_empty_reference_never_passes(self):
        for kind in ('duplicate','blank','unknown','empty'):
            raw=fixtures.verdict(self.candidate)
            refs=raw['decisions'][0]['evidenceRefs']
            if kind=='duplicate':refs.append(refs[0])
            elif kind=='empty':refs.clear()
            else:refs[0]=' ' if kind=='blank' else 'unknown-source-ref'
            with self.subTest(kind=kind),self.assertRaises(ValueError):
                continuity.validate_response(raw,self.candidate,**self.inputs)

    def test_unresolved_preserves_every_byte_and_cannot_claim_native_validation(self):
        before=deepcopy(self.inputs)
        result=continuity.validate_response(fixtures.verdict(self.candidate,False),self.candidate,**self.inputs)
        self.assertEqual(result['body'],before['body_checkpoint']['body'])
        self.assertEqual(result['patches'],[])
        self.assertTrue(result['requiresNativeReceiptValidation'])
        self.assertEqual(result['status'],'pending-native-receipt-validation')
        self.assertFalse(result['factualAccuracyVerified'])
        self.assertEqual(self.inputs,before)


if __name__=='__main__':unittest.main()
