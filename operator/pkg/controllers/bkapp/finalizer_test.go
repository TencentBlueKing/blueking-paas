/*
 * TencentBlueKing is pleased to support the open source community by making
 * 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
 * Copyright (C) Tencent. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except
 * in compliance with the License. You may obtain a copy of the License at
 *
 *	http://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under
 * the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
 * either express or implied. See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * We undertake not to change the open source license (MIT license) applicable
 * to the current version of the project delivered to anyone in the future.
 */

package bkapp

import (
	"context"
	"time"

	. "github.com/onsi/ginkgo/v2"
	. "github.com/onsi/gomega"
	"github.com/samber/lo"
	appsv1 "k8s.io/api/apps/v1"
	corev1 "k8s.io/api/core/v1"
	networkingv1 "k8s.io/api/networking/v1"
	apimeta "k8s.io/apimachinery/pkg/api/meta"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"sigs.k8s.io/controller-runtime/pkg/client/fake"
	"sigs.k8s.io/controller-runtime/pkg/controller/controllerutil"

	paasv1alpha1 "bk.tencent.com/paas-app-operator/api/v1alpha1"
	paasv1alpha2 "bk.tencent.com/paas-app-operator/api/v1alpha2"
	"bk.tencent.com/paas-app-operator/pkg/config"
	"bk.tencent.com/paas-app-operator/pkg/controllers/bkapp/common/names"
)

var _ = Describe("Test BkappFinalizer", func() {
	var bkapp *paasv1alpha2.BkApp
	var pod *corev1.Pod
	var builder *fake.ClientBuilder
	var scheme *runtime.Scheme

	BeforeEach(func() {
		bkapp = &paasv1alpha2.BkApp{
			TypeMeta: metav1.TypeMeta{
				Kind:       paasv1alpha2.KindBkApp,
				APIVersion: paasv1alpha2.GroupVersion.String(),
			},
			ObjectMeta: metav1.ObjectMeta{
				Name:      "bkapp-sample",
				Namespace: "default",
			},
			Spec: paasv1alpha2.AppSpec{
				Build: paasv1alpha2.BuildConfig{
					Image: "nginx:latest",
				},
				Processes: []paasv1alpha2.Process{
					{
						Name:         "web",
						Replicas:     paasv1alpha2.ReplicasTwo,
						ResQuotaPlan: paasv1alpha2.ResQuotaPlanDefault,
						TargetPort:   80,
					},
				},
			},
		}

		pod = &corev1.Pod{
			TypeMeta: metav1.TypeMeta{
				Kind:       "Pod",
				APIVersion: "v1",
			},
			ObjectMeta: metav1.ObjectMeta{
				Name:      names.PreReleaseHook(bkapp),
				Namespace: bkapp.Namespace,
				Labels: map[string]string{
					paasv1alpha2.BkAppNameKey:    bkapp.GetName(),
					paasv1alpha2.ResourceTypeKey: "hook",
					paasv1alpha2.HookTypeKey:     "pre-release",
				},
				OwnerReferences: []metav1.OwnerReference{
					*metav1.NewControllerRef(bkapp, schema.GroupVersionKind{
						Group:   paasv1alpha2.GroupVersion.Group,
						Version: paasv1alpha2.GroupVersion.Version,
						Kind:    paasv1alpha2.KindBkApp,
					}),
				},
			},
		}

		builder = fake.NewClientBuilder()
		scheme = runtime.NewScheme()
		_ = paasv1alpha2.AddToScheme(scheme)
		_ = appsv1.AddToScheme(scheme)
		_ = corev1.AddToScheme(scheme)
		_ = networkingv1.AddToScheme(scheme)
		builder.WithScheme(scheme)
	})

	Context("test allHooksFinishedOrTimeout", func() {
		It("no any pods", func() {
			r := NewBkappFinalizer(builder.Build())
			finished, err := r.allHooksFinishedOrTimeout(context.Background(), bkapp)

			Expect(err).NotTo(HaveOccurred())
			Expect(finished).To(BeTrue())
		})

		It("no any running pods", func() {
			pod.Status.Phase = corev1.PodSucceeded
			r := NewBkappFinalizer(builder.WithObjects(pod).Build())

			finished, err := r.allHooksFinishedOrTimeout(context.Background(), bkapp)

			Expect(err).NotTo(HaveOccurred())
			Expect(finished).To(BeTrue())
		})

		It("with running pods", func() {
			pod.Status.Phase = corev1.PodRunning
			r := NewBkappFinalizer(builder.WithObjects(pod).Build())

			finished, err := r.allHooksFinishedOrTimeout(context.Background(), bkapp)

			Expect(err).NotTo(HaveOccurred())
			Expect(finished).To(BeFalse())
		})

		It("ignores running hooks past the configured timeout", func() {
			originalConfig := config.Global
			DeferCleanup(config.SetConfig, originalConfig)
			config.SetConfig(&paasv1alpha1.ProjectConfig{HookExecuteTimeoutSeconds: 120})

			pod.Status.Phase = corev1.PodRunning
			pod.Status.StartTime = lo.ToPtr(metav1.NewTime(time.Now().Add(-3 * time.Minute)))
			r := NewBkappFinalizer(builder.WithObjects(pod).Build())

			finished, err := r.allHooksFinishedOrTimeout(context.Background(), bkapp)

			Expect(err).NotTo(HaveOccurred())
			Expect(finished).To(BeTrue())
		})
	})

	Context("test Reconcile", func() {
		BeforeEach(func() {
			controllerutil.AddFinalizer(bkapp, paasv1alpha2.BkAppFinalizerName)
			deletionTimestamp := metav1.Now()
			bkapp.DeletionTimestamp = &deletionTimestamp
		})

		It("test normal", func() {
			r := NewBkappFinalizer(builder.WithObjects(bkapp).Build())

			ret := r.Reconcile(context.Background(), bkapp)

			Expect(ret.Error()).NotTo(HaveOccurred())
			Expect(r.Reconcile(context.Background(), bkapp).ShouldAbort()).To(BeFalse())
			Expect(controllerutil.ContainsFinalizer(bkapp, paasv1alpha2.BkAppFinalizerName)).To(BeFalse())
		})

		It("test be blocked", func() {
			pod.Status.Phase = corev1.PodRunning
			r := NewBkappFinalizer(builder.WithObjects(bkapp, pod).Build())

			ret := r.Reconcile(context.Background(), bkapp)

			Expect(ret.Error()).NotTo(HaveOccurred())
			Expect(r.Reconcile(context.Background(), bkapp).ShouldAbort()).To(BeTrue())
			Expect(controllerutil.ContainsFinalizer(bkapp, paasv1alpha2.BkAppFinalizerName)).To(BeTrue())

			cond := apimeta.FindStatusCondition(bkapp.Status.Conditions, paasv1alpha2.AppAvailable)
			Expect(cond.Reason).To(Equal("Terminating"))
		})
	})
})
